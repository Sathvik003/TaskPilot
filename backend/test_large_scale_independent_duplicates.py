import os
import sys
import time
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from organizer.classifier import CATEGORY_APPLICATIONS, CATEGORY_PDFS
from organizer.duplicates import hash_file_sha256
from organizer.execution import (
    execute_duplicate_review_plan,
    execute_organization_plan,
)
from organizer.history import init_db
from organizer.rollback import rollback_session
from organizer.scan_jobs import get_scan_job_status, start_scan_job
from organizer.scanner import scan_folder
from organizer.schemas import (
    ApproveDuplicateReviewItem,
    ApproveMoveItem,
    DuplicateReviewExecuteRequest,
    ExecuteRequest,
    RollbackRequest,
)


class TestLargeScaleAndIndependentDuplicates(unittest.TestCase):
    """
    Synthetic isolated tests verifying:
    - Separation of scanning, classification, normal organization eligibility, and duplicate detection
    - Protection of application installers, shortcuts, and installed app directories during organization
    - Participation of readable apps/unrecognized files in SHA-256 duplicate detection
    - Central Desktop\\Duplicates review move + rollback
    - Background scan job progress tracking & 50,000+ file scalability
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name).resolve()
        self.scan_root = str(self.base_path / "UserFixture")
        self.desktop_path = str(self.base_path / "MockDesktop")
        self.desktop_duplicates = str(Path(self.desktop_path) / "Duplicates")
        os.makedirs(self.scan_root, exist_ok=True)
        os.makedirs(self.desktop_path, exist_ok=True)
        self.db_path = str(self.base_path / "test_indep_history.db")
        init_db(db_path=self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write_file(self, rel_path: str, content: bytes, base: str | None = None) -> str:
        root = base or self.scan_root
        full_path = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(content)
        return str(Path(full_path).resolve())

    def test_01_installers_excluded_from_org_but_detected_as_duplicates_and_rollback(self):
        # Create identical-content installers across Downloads and Desktop fixtures (with different names)
        installer_bytes = b"MZ_INSTALLER_PAYLOAD_" * 5000  # > 64KB chunk size
        orig_exe = self._write_file("Downloads/chrome_setup_v1.exe", installer_bytes)
        dup_exe = self._write_file("Desktop/backup/installer_copy.exe", installer_bytes)
        dup_msi = self._write_file("Downloads/older/setup_archive.msi", installer_bytes)
        safe_pdf = self._write_file("Downloads/manual.pdf", b"%PDF-1.4 safe user doc" * 20)

        with patch("organizer.duplicates.get_central_duplicates_dir", return_value=self.desktop_duplicates):
            scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)

        self.assertEqual(scan.summary.total_files, 4)
        self.assertEqual(scan.duplicates.participating_files_count, 4)
        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)

        dup_group = scan.duplicates.groups[0]
        self.assertEqual(dup_group.copy_count, 3)
        self.assertEqual({f.path for f in dup_group.files}, {orig_exe, dup_exe, dup_msi})

        # Organization plan must ONLY propose moving safe_pdf, while excluding all 3 installers
        plan = scan.organization_plan
        self.assertEqual(plan.move_count, 1)
        self.assertEqual(plan.excluded_count, 3)
        self.assertEqual(plan.exclusion_breakdown.get("application_installer"), 3)
        entries_by_path = {e.original_path: e for e in plan.entries}
        self.assertEqual(entries_by_path[safe_pdf].proposed_action, "MOVE")
        for app_path in (orig_exe, dup_exe, dup_msi):
            self.assertEqual(entries_by_path[app_path].proposed_action, "EXCLUDE")
            self.assertEqual(entries_by_path[app_path].status, "EXCLUDED_UNSAFE")

        # Execute normal organization with forged MoveItem for orig_exe -> backend must skip orig_exe and only move safe_pdf
        org_exec = execute_organization_plan(
            ExecuteRequest(
                folder_path=self.scan_root,
                approved_moves=[
                    ApproveMoveItem(original_path=orig_exe, category=CATEGORY_APPLICATIONS),
                    ApproveMoveItem(original_path=safe_pdf, category=CATEGORY_PDFS),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
        )
        self.assertEqual(org_exec.completed_count, 1)
        self.assertEqual(org_exec.skipped_count, 1)
        self.assertTrue(os.path.exists(orig_exe))  # Protected from normal organization!

        # User explicitly approves moving redundant copies of the installer to Desktop\Duplicates
        retained = dup_group.suggested_retained_path
        redundant = [f.path for f in dup_group.files if f.path != retained]
        dup_exec = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_duplicates=[
                    ApproveDuplicateReviewItem(
                        original_path=p,
                        expected_hash=dup_group.file_hash,
                        expected_size_bytes=dup_group.file_size_bytes,
                        retained_copy_path=retained,
                        group_id=dup_group.group_id,
                    )
                    for p in redundant
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(dup_exec.status, "COMPLETED")
        self.assertEqual(dup_exec.completed_count, 2)
        self.assertTrue(os.path.exists(retained))

        # Rollback restores redundant installer copies back to exact original paths
        rb = rollback_session(
            RollbackRequest(session_id=dup_exec.session_id),
            db_path=self.db_path,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(rb.status, "ROLLED_BACK")
        for p in redundant:
            self.assertTrue(os.path.exists(p))
            self.assertEqual(hash_file_sha256(p), dup_group.file_hash)

    def test_02_shortcuts_and_installed_app_dirs_protected_while_custom_ext_duplicates_found(self):
        # 1. Desktop shortcuts
        shortcut1 = self._write_file("Desktop/MyApp.lnk", b"SHORTCUT_BINARY_DATA_" * 10)
        shortcut2 = self._write_file("Desktop/Link.url", b"[InternetShortcut]\nURL=https://example.com\n")
        # 2. Installed application directory with .exe + .dll + uninstaller + app config
        app_exe = self._write_file("Programs/CoolTool/CoolTool.exe", b"APP_EXE_MAIN_" * 20)
        app_dll = self._write_file("Programs/CoolTool/runtime.dll", b"APP_DLL_SHARED_" * 20)
        self._write_file("Programs/CoolTool/unins000.exe", b"UNINSTALLER" * 20)
        app_cfg = self._write_file("Programs/CoolTool/data/config.json", b'{"installed": true}')
        # 3. Same filename with different content (NOT duplicates)
        self._write_file("Documents/a/report.txt", b"Quarter 1 sales figures")
        self._write_file("Documents/b/report.txt", b"Quarter 2 sales figures")
        # 4. Different extensions & unrecognized extensions with identical content (ARE duplicates!)
        custom_payload = b"IDENTICAL_BINARY_ACROSS_CUSTOM_EXT_" * 50
        ext_bin = self._write_file("Videos/clip.bin", custom_payload)
        ext_xyz = self._write_file("Music/unrecognized.xyz99", custom_payload)
        ext_no = self._write_file("Documents/RAW_BLOB", custom_payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        plan = scan.organization_plan
        entries = {e.original_path: e for e in plan.entries}

        # Shortcuts & all files inside installed app dir must be EXCLUDE
        self.assertEqual(entries[shortcut1].proposed_action, "EXCLUDE")
        self.assertEqual(entries[shortcut1].exclusion_category, "application_shortcut")
        self.assertEqual(entries[shortcut2].proposed_action, "EXCLUDE")
        self.assertEqual(entries[shortcut2].exclusion_category, "application_shortcut")

        for p in (app_exe, app_dll, app_cfg):
            self.assertEqual(entries[p].proposed_action, "EXCLUDE")
            self.assertEqual(entries[p].exclusion_category, "installed_app_directory")

        # Direct execution attempt to organize shortcut or installed app config must skip safely
        exec_blocked = execute_organization_plan(
            ExecuteRequest(
                folder_path=self.scan_root,
                approved_moves=[
                    ApproveMoveItem(original_path=shortcut1, category=CATEGORY_APPLICATIONS),
                    ApproveMoveItem(original_path=app_cfg, category="Code"),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
        )
        self.assertEqual(exec_blocked.completed_count, 0)
        self.assertEqual(exec_blocked.skipped_count, 2)
        self.assertTrue(os.path.exists(shortcut1))
        self.assertTrue(os.path.exists(app_cfg))

        # Identical-content unrecognized/custom extension files must be grouped together
        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)
        dup_paths = {f.path for f in scan.duplicates.groups[0].files}
        self.assertEqual(dup_paths, {ext_bin, ext_xyz, ext_no})

    def test_03_large_folder_50000_files_benchmark_and_background_job(self):
        # Populate a 50,000-file synthetic personal folder (Downloads + Documents + Desktop layout)
        # with subdirectories, installers, shortcuts, installed app folder, unique files, and duplicate pairs
        total_files = 50000
        subfolders = [
            Path(self.scan_root) / area / f"tier_{i % 25}" / f"bucket_{i % 100}"
            for area in ("Downloads", "Documents", "Pictures")
            for i in range(40)
        ]
        # Deduplicate subfolder paths (~120 folders)
        subfolders = list(dict.fromkeys(subfolders))
        for sf in subfolders:
            sf.mkdir(parents=True, exist_ok=True)

        created = 0
        # 1. Duplicate installers (5 pairs = 10 files, > 64KB)
        for i in range(5):
            payload = (f"BIG_INSTALLER_{i}_".encode("ascii") * 4500)
            (subfolders[i % len(subfolders)] / f"installer_orig_{i}.exe").write_bytes(payload)
            (subfolders[(i + 7) % len(subfolders)] / f"installer_copy_{i}.msi").write_bytes(payload)
            created += 2

        # 2. Regular document/media duplicates (45 pairs = 90 files)
        for i in range(45):
            payload = f"DOC_DUP_PAIR_{i}_".encode("ascii") + (b"Z" * 512)
            (subfolders[i % len(subfolders)] / f"doc_a_{i}.pdf").write_bytes(payload)
            (subfolders[(i + 11) % len(subfolders)] / f"doc_b_{i}.bin").write_bytes(payload)
            created += 2

        # 3. Desktop shortcuts + small installed app dir (protected from organization)
        desktop_dir = Path(self.scan_root) / "Desktop"
        desktop_dir.mkdir(exist_ok=True)
        for i in range(20):
            (desktop_dir / f"AppShortcut_{i}.lnk").write_bytes(f"LNK_{i}".encode("ascii"))
            created += 1

        installed_app = Path(self.scan_root) / "Programs" / "SampleSuite"
        installed_app.mkdir(parents=True, exist_ok=True)
        (installed_app / "Suite.exe").write_bytes(b"SUITE_EXE")
        (installed_app / "core.dll").write_bytes(b"CORE_DLL")
        (installed_app / "ui.pak").write_bytes(b"UI_PAK")
        created += 3

        # 4. Fill remainder up to 50,000 unique readable files across mixed formats
        exts = [".pdf", ".jpg", ".docx", ".xlsx", ".mp4", ".zip", ".py", ".txt", ".exe", ".dat"]
        while created < total_files:
            ext = exts[created % len(exts)]
            sf = subfolders[created % len(subfolders)]
            f_path = sf / f"file_{created:06d}{ext}"
            # Unique lengths / unique prefix bytes
            f_path.write_bytes(f"U{created:06d}".encode("ascii") + b"A" * (64 + (created % 256)))
            created += 1

        tracemalloc.start()
        job = start_scan_job(
            folder_path=self.scan_root,
            include_subfolders=True,
            detect_duplicates=True,
            generate_plan=True,
            recent_buffer_seconds=0,
        )
        t0 = time.perf_counter()
        final_status = None
        while True:
            st = get_scan_job_status(job.job_id)
            self.assertIsNotNone(st)
            if st.status == "COMPLETED":
                final_status = st
                break
            self.assertNotEqual(st.status, "FAILED", f"Scan job failed: {st.error}")
            time.sleep(0.05)
        elapsed = time.perf_counter() - t0
        _, peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        res = final_status.result
        self.assertIsNotNone(res)
        self.assertEqual(res.summary.total_files, total_files)
        self.assertEqual(res.duplicates.participating_files_count, total_files)
        self.assertEqual(res.duplicates.total_duplicate_groups, 50)
        self.assertEqual(res.organization_plan.total_files, total_files)
        # Installers (.exe/.msi), 20 .lnk shortcuts, and 3 installed app files MUST be excluded
        self.assertGreater(res.organization_plan.excluded_count, 4900)
        self.assertEqual(
            res.organization_plan.eligible_count + res.organization_plan.excluded_count,
            total_files,
        )

        print("\n==================================================")
        print(f"50,000-FILE BACKGROUND SCAN RESULT:")
        print(f"  * Files Discovered:          {res.summary.total_files:,}")
        print(f"  * Eligible for Organization: {res.organization_plan.eligible_count:,} (Moves: {res.organization_plan.move_count:,})")
        print(f"  * Excluded from Organization:{res.organization_plan.excluded_count:,} {res.organization_plan.exclusion_breakdown}")
        print(f"  * Duplicate Participating:   {res.duplicates.participating_files_count:,}")
        print(f"  * Duplicate Groups Found:    {res.duplicates.total_duplicate_groups}")
        print(f"  * Elapsed Time (Job):        {elapsed:.3f} s")
        print(f"  * Peak Memory:               {peak_mem / (1024 * 1024):.2f} MB")
        print("==================================================")


if __name__ == "__main__":
    unittest.main()
