import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure backend directory is on sys.path for consistent imports
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from organizer.duplicates import find_duplicates, hash_file_sha256

EMPTY_FILE_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
from organizer.execution import (
    execute_duplicate_review_plan,
    get_safe_duplicate_review_path,
    preview_duplicate_review_plan,
)
from organizer.history import get_session, init_db
from organizer.rollback import rollback_session
from organizer.scanner import scan_folder
from organizer.schemas import (
    ApproveDuplicateReviewItem,
    DuplicateReviewExecuteRequest,
    DuplicateReviewPreviewRequest,
    RollbackRequest,
    ScannedFile,
)
from organizer.utils import (
    get_central_duplicates_dir,
    resolve_windows_desktop_path,
    validate_review_folder_name,
)


class TestDuplicateReviewFolder(unittest.TestCase):
    """Comprehensive synthetic tests for global SHA-256 duplicate detection and central Desktop\\Duplicates review."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name).resolve()
        self.scan_root = str(self.base_path / "ScannedFolder")
        self.desktop_path = str(self.base_path / "MockOneDriveDesktop")
        self.desktop_duplicates = str(Path(self.desktop_path) / "Duplicates")
        os.makedirs(self.scan_root, exist_ok=True)
        os.makedirs(self.desktop_path, exist_ok=True)
        self.db_path = str(self.base_path / "test_history.db")
        init_db(db_path=self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_file(self, rel_path: str, content: bytes, base: str | None = None) -> str:
        root = base or self.scan_root
        full_path = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(content)
        return str(Path(full_path).resolve())

    def _to_approve_items(self, group, paths: list[str]) -> list[ApproveDuplicateReviewItem]:
        return [
            ApproveDuplicateReviewItem(
                original_path=p,
                expected_hash=group.file_hash,
                expected_size_bytes=group.file_size_bytes,
                retained_copy_path=group.suggested_retained_path,
                group_id=group.group_id,
            )
            for p in paths
        ]

    # 1. Same content with different filenames
    def test_01_same_content_different_filenames(self):
        payload = b"Identical PDF binary stream\n" * 64
        p1 = self._create_file("report.pdf", payload)
        p2 = self._create_file("notes.pdf", payload)
        p3 = self._create_file("backup/important_copy.pdf", payload)

        with patch("organizer.duplicates.get_central_duplicates_dir", return_value=self.desktop_duplicates):
            scan = scan_folder(
                self.scan_root,
                include_subfolders=True,
                detect_duplicates=True,
                recent_buffer_seconds=0,
            )

        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)
        self.assertEqual(scan.duplicates.total_duplicate_files, 3)
        self.assertEqual(scan.duplicates.redundant_copies_count, 2)
        self.assertEqual(scan.duplicates.central_duplicates_path, self.desktop_duplicates)

        group = scan.duplicates.groups[0]
        self.assertEqual(group.file_hash, hash_file_sha256(p1))
        found_paths = {f.path for f in group.files}
        self.assertEqual(found_paths, {p1, p2, p3})

    # 2. Same content across nested subdirectories / folders -> moves to Desktop\Duplicates (never scan_root\Duplicates)
    def test_02_same_content_across_nested_subfolders_moves_to_desktop(self):
        payload = b"Nested cross-folder duplicate payload " * 40
        p1 = self._create_file("a/root_copy.txt", payload)
        p2 = self._create_file("b/nested/deep/copy_two.txt", payload)
        p3 = self._create_file("c/archive/copy_three.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)
        group = scan.duplicates.groups[0]

        retained = group.suggested_retained_path
        redundant = [f.path for f in group.files if f.path != retained]
        self.assertEqual(len(redundant), 2)

        items = self._to_approve_items(group, redundant)
        preview = preview_duplicate_review_plan(
            DuplicateReviewPreviewRequest(folder_path=self.scan_root, selected_duplicates=items),
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(preview.desktop_path, self.desktop_path)
        self.assertEqual(preview.review_folder_path, self.desktop_duplicates)
        self.assertEqual(preview.eligible_moves_count, 2)

        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(result.completed_count, 2)
        self.assertTrue(os.path.exists(retained))
        self.assertFalse(os.path.exists(os.path.join(self.scan_root, "Duplicates")))
        for op in result.operations:
            self.assertTrue(op.destination_path.startswith(self.desktop_duplicates))
            self.assertTrue(os.path.exists(op.destination_path))
            self.assertEqual(hash_file_sha256(op.destination_path), group.file_hash)

    # 3. Same filename & size with different contents -> NOT duplicates
    def test_03_same_filename_and_size_different_contents_not_duplicates(self):
        c1 = b"AAAA1111" * 25
        c2 = b"BBBB2222" * 25
        self.assertEqual(len(c1), len(c2))
        self._create_file("dir1/same_name.txt", c1)
        self._create_file("dir2/same_name.txt", c2)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        self.assertEqual(scan.summary.total_files, 2)
        self.assertEqual(scan.duplicates.total_duplicate_groups, 0)
        self.assertEqual(scan.duplicates.total_duplicate_files, 0)

    # 4. Multiple copies (3+): retains 1 untouched, moves only selected subset
    def test_04_multiple_copies_retains_one_moves_selected_only(self):
        payload = b"Four identical copies test data " * 32
        self._create_file("keep_me.dat", payload)
        c2 = self._create_file("sub1/copy2.dat", payload)
        c3 = self._create_file("sub2/copy3.dat", payload)
        c4 = self._create_file("sub3/copy4.dat", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        self.assertEqual(group.copy_count, 4)

        retained = group.suggested_retained_path
        redundant = [f.path for f in group.files if f.path != retained]
        # Select only first 2 of the 3 redundant copies
        selected = redundant[:2]
        unselected = redundant[2]

        items = self._to_approve_items(group, selected)
        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 2)
        self.assertTrue(os.path.exists(retained))
        self.assertTrue(os.path.exists(unselected))
        for moved_src in selected:
            self.assertFalse(os.path.exists(moved_src))
        # Also test moving unselected when original retained & c4 remain
        self.assertTrue(os.path.exists(c4) or not (c4 in selected))
        self.assertEqual(len(os.listdir(self.desktop_duplicates)), 2)

    # 5. Zero-byte duplicate files handling
    def test_05_zero_byte_files_handling(self):
        z1 = self._create_file("empty1.txt", b"")
        z2 = self._create_file("sub/empty2.txt", b"")
        z3 = self._create_file("sub2/empty3.txt", b"")

        # Default scan excludes empty files safely
        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        self.assertEqual(scan.duplicates.total_duplicate_groups, 0)
        self.assertEqual(scan.duplicates.excluded_empty_files_count, 3)

        # Explicitly grouping 0-byte files verifies empty SHA-256 works without division-by-zero
        scanned_models = [
            ScannedFile(
                name=os.path.basename(p),
                path=p,
                extension=".txt",
                size_bytes=0,
                size_formatted="0 B",
                modified_date="2026-01-01T00:00:00+00:00",
                category="Documents",
            )
            for p in (z1, z2, z3)
        ]
        summary = find_duplicates(scanned_models, scan_root=self.scan_root, exclude_empty_files=False)
        self.assertEqual(summary.total_duplicate_groups, 1)
        self.assertEqual(summary.groups[0].file_hash, EMPTY_FILE_SHA256)
        self.assertEqual(summary.groups[0].copy_count, 3)

    # 6. Different extensions with identical content
    def test_06_different_extensions_identical_content(self):
        payload = b"Exact same bytes across extensions\n" * 20
        p_txt = self._create_file("alpha.txt", payload)
        p_md = self._create_file("beta.md", payload)
        p_bin = self._create_file("gamma.bin", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)
        group = scan.duplicates.groups[0]
        self.assertEqual({f.path for f in group.files}, {p_txt, p_md, p_bin})

        redundant = [f.path for f in group.files if f.path != group.suggested_retained_path]
        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_duplicates=self._to_approve_items(group, redundant),
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 2)
        moved_names = sorted(os.listdir(self.desktop_duplicates))
        expected_names = sorted(os.path.basename(p) for p in redundant)
        self.assertEqual(moved_names, expected_names)

    # 7. Destination filename collisions within same move batch
    def test_07_destination_filename_collisions_preserve_extension(self):
        payload = b"Collision filename content\n" * 30
        self._create_file("folder_a/notes.txt", payload)
        c2 = self._create_file("folder_b/notes.txt", payload)
        c3 = self._create_file("folder_c/notes.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        redundant = [f.path for f in group.files if f.path != group.suggested_retained_path]
        self.assertEqual(len(redundant), 2)

        items = self._to_approve_items(group, redundant)
        preview = preview_duplicate_review_plan(
            DuplicateReviewPreviewRequest(folder_path=self.scan_root, selected_duplicates=items),
            desktop_dir_override=self.desktop_path,
        )
        preview_dests = [os.path.basename(e.proposed_destination_path) for e in preview.entries]
        self.assertEqual(preview_dests, ["notes.txt", "notes_dup_1.txt"])

        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 2)
        self.assertEqual(sorted(os.listdir(self.desktop_duplicates)), ["notes.txt", "notes_dup_1.txt"])
        self.assertFalse(os.path.exists(c2))
        self.assertFalse(os.path.exists(c3))
        for op in result.operations:
            self.assertEqual(hash_file_sha256(op.destination_path), group.file_hash)

    # 8. Existing files already in Desktop\Duplicates never overwritten
    def test_08_existing_files_in_desktop_duplicates_not_overwritten(self):
        existing_bytes = b"Pre-existing file on Desktop\\Duplicates\n"
        self._create_file("notes.txt", existing_bytes, base=self.desktop_duplicates)
        self._create_file("notes_dup_1.txt", b"Another existing file\n", base=self.desktop_duplicates)

        payload = b"New scanned duplicate batch\n" * 25
        self._create_file("orig/notes.txt", payload)
        c2 = self._create_file("copy/notes.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        redundant = [c2] if group.suggested_retained_path != c2 else [
            f.path for f in group.files if f.path != group.suggested_retained_path
        ]

        safe_path = get_safe_duplicate_review_path(self.desktop_duplicates, "notes.txt")
        self.assertEqual(os.path.basename(safe_path), "notes_dup_2.txt")

        items = self._to_approve_items(group, redundant)
        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 1)
        self.assertEqual(os.path.basename(result.operations[0].destination_path), "notes_dup_2.txt")
        # Verify pre-existing file bytes remained untouched
        with open(os.path.join(self.desktop_duplicates, "notes.txt"), "rb") as f:
            self.assertEqual(f.read(), existing_bytes)

    # 9. Modified files between preview and execution rejected via SHA-256 mismatch
    def test_09_modified_file_between_preview_and_execute_rejected(self):
        payload = b"Original content before modification\n" * 20
        retained = self._create_file("retained.txt", payload)
        target = self._create_file("sub/target.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        other = target if group.suggested_retained_path == retained else retained

        items = self._to_approve_items(group, [other])

        # Preview succeeds before the unexpected external modification
        preview = preview_duplicate_review_plan(
            DuplicateReviewPreviewRequest(folder_path=self.scan_root, selected_duplicates=items),
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(preview.eligible_moves_count, 1)

        # Mutate content with IDENTICAL byte length to verify SHA-256 mismatch detection
        modified_same_len = b"X" * len(payload)
        with open(other, "wb") as f:
            f.write(modified_same_len)

        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 0)
        self.assertEqual(result.skipped_count, 1)
        self.assertIn("sha-256 digest mismatch", result.operations[0].message.lower())
        self.assertTrue(os.path.exists(other))
        self.assertFalse(os.path.exists(self.desktop_duplicates))

        # Mutate size as well to verify size-mismatch guard
        with open(other, "wb") as f:
            f.write(b"shorter")
        result_size = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result_size.completed_count, 0)
        self.assertEqual(result_size.skipped_count, 1)
        self.assertIn("file size modified since scan", result_size.operations[0].message.lower())

    # 10. Retained original protection & strict 'Duplicates' folder name enforcement
    def test_10_retained_original_protection_and_folder_name_enforcement(self):
        payload = b"Two copies only - protect retained original\n" * 20
        p1 = self._create_file("first.txt", payload)
        p2 = self._create_file("sub/second.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        retained = group.suggested_retained_path
        other = p2 if retained == p1 else p1

        # 10a: Non-'Duplicates' folder name must be rejected by preview & execute
        self.assertEqual(validate_review_folder_name("Duplicates", self.desktop_path), "Duplicates")
        with self.assertRaises(ValueError):
            preview_duplicate_review_plan(
                DuplicateReviewPreviewRequest(
                    folder_path=self.scan_root,
                    review_folder_name="OtherFolder",
                    selected_duplicates=self._to_approve_items(group, [other]),
                ),
                desktop_dir_override=self.desktop_path,
            )
        with self.assertRaises(ValueError):
            execute_duplicate_review_plan(
                DuplicateReviewExecuteRequest(
                    folder_path=self.scan_root,
                    review_folder_name="OtherFolder",
                    approved_duplicates=self._to_approve_items(group, [other]),
                ),
                db_path=self.db_path,
                recent_buffer_seconds=0,
                desktop_dir_override=self.desktop_path,
            )

        # 10b: Requesting ONLY the retained copy explicitly is blocked in preview and execute
        bad_item = ApproveDuplicateReviewItem(
            original_path=retained,
            expected_hash=group.file_hash,
            expected_size_bytes=group.file_size_bytes,
            retained_copy_path=retained,
            group_id=group.group_id,
        )
        preview = preview_duplicate_review_plan(
            DuplicateReviewPreviewRequest(folder_path=self.scan_root, selected_duplicates=[bad_item]),
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(preview.eligible_moves_count, 0)
        self.assertEqual(preview.retained_copies_protected, 1)
        self.assertTrue(preview.entries[0].is_retained_copy)

        # 10c: Requesting BOTH copies (trying to empty the entire group) still retains 1 safely
        both_items = [
            ApproveDuplicateReviewItem(
                original_path=other,
                expected_hash=group.file_hash,
                expected_size_bytes=group.file_size_bytes,
                retained_copy_path=retained,
                group_id=group.group_id,
            ),
            bad_item,
        ]
        result = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=both_items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(result.completed_count, 1)
        self.assertEqual(result.skipped_count, 1)
        self.assertTrue(os.path.exists(retained))
        self.assertFalse(os.path.exists(other))

    # 11. Full rollback from Desktop\Duplicates to exact original paths + hash verification
    def test_11_full_rollback_restores_exact_paths_and_hashes(self):
        payload = b"Rollback integrity payload\n" * 45
        p_keep = self._create_file("keep.txt", payload)
        p_dup1 = self._create_file("dir1/same.txt", payload)
        p_dup2 = self._create_file("dir2/sub/same.txt", payload)

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]
        redundant = [f.path for f in group.files if f.path != group.suggested_retained_path]

        items = self._to_approve_items(group, redundant)
        exec_res = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(exec_res.completed_count, 2)
        details = get_session(exec_res.session_id, db_path=self.db_path)
        self.assertIsNotNone(details)
        summary_data = json.loads(details["summary_json"])
        self.assertEqual(summary_data["operation_type"], "DUPLICATE_REVIEW_MOVE")

        rb_res = rollback_session(
            RollbackRequest(session_id=exec_res.session_id),
            db_path=self.db_path,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(rb_res.status, "ROLLED_BACK")
        self.assertEqual(rb_res.restored_count, 2)
        self.assertEqual(rb_res.failed_count, 0)

        for p in (p_keep, p_dup1, p_dup2):
            self.assertTrue(os.path.exists(p))
            self.assertEqual(hash_file_sha256(p), group.file_hash)

        # No files should remain in Desktop\Duplicates after full rollback
        if os.path.exists(self.desktop_duplicates):
            self.assertEqual(os.listdir(self.desktop_duplicates), [])

        # Second rollback attempt must be rejected
        with self.assertRaises(ValueError):
            rollback_session(
                RollbackRequest(session_id=exec_res.session_id),
                db_path=self.db_path,
                desktop_dir_override=self.desktop_path,
            )

    # 12. Desktop path resolution (including redirected OneDrive Desktop) & scanner pruning
    def test_12_desktop_path_resolution_redirected_and_safety(self):
        redirected_desktop = str(self.base_path / "OneDrive" / "Documents" / "Desktop")
        os.makedirs(redirected_desktop, exist_ok=True)

        with patch("organizer.utils._query_windows_shell_desktop", return_value=redirected_desktop):
            resolved = resolve_windows_desktop_path()
            central = get_central_duplicates_dir()
        self.assertEqual(str(resolved), str(Path(redirected_desktop).resolve()))
        self.assertEqual(central, str((Path(redirected_desktop) / "Duplicates").resolve()))

        # Forbidden system path or drive root passed as Desktop override must be rejected
        with self.assertRaises(ValueError):
            resolve_windows_desktop_path(desktop_override=r"C:\Windows\System32")
        with self.assertRaises(ValueError):
            resolve_windows_desktop_path(desktop_override=r"C:\\")

        # Real host Desktop resolution (strictly read-only check)
        real_desktop = resolve_windows_desktop_path()
        self.assertTrue(real_desktop.exists() and real_desktop.is_dir())
        self.assertEqual(real_desktop.name.lower(), "desktop")

        # Scanner must prune Desktop\Duplicates if parent directory is scanned
        payload = b"Already in Desktop Duplicates" * 20
        self._create_file("Downloads/file1.txt", payload, base=str(self.base_path))
        self._create_file("MockOneDriveDesktop/Duplicates/file2.txt", payload, base=str(self.base_path))
        with patch("organizer.scanner.get_central_duplicates_dir", return_value=self.desktop_duplicates):
            parent_scan = scan_folder(
                str(self.base_path),
                include_subfolders=True,
                detect_duplicates=True,
                recent_buffer_seconds=0,
            )
        scanned_paths = {os.path.normcase(e.original_path) for e in parent_scan.organization_plan.entries}
        self.assertFalse(any("duplicates" in p for p in scanned_paths))

    # 13. Protected paths, outside-root, and symlink/junction safeguards
    def test_13_protected_paths_and_symlink_junction_safeguards(self):
        payload = b"Security safeguard payload\n" * 20
        retained = self._create_file("safe_keep.txt", payload)
        dup_copy = self._create_file("safe_dup.txt", payload)
        outside_file = self._create_file("outside.txt", payload, base=str(self.base_path))

        scan = scan_folder(self.scan_root, include_subfolders=True, detect_duplicates=True, recent_buffer_seconds=0)
        group = scan.duplicates.groups[0]

        # 13a: Outside-root source is rejected cleanly
        outside_item = ApproveDuplicateReviewItem(
            original_path=outside_file,
            expected_hash=group.file_hash,
            expected_size_bytes=group.file_size_bytes,
            retained_copy_path=retained,
            group_id=group.group_id,
        )
        res_outside = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=[outside_item]),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res_outside.completed_count, 0)
        self.assertEqual(res_outside.skipped_count, 1)
        self.assertIn("outside", res_outside.operations[0].message.lower())

        # 13b: Symlink/junction source file blocked cleanly
        other = dup_copy if group.suggested_retained_path == retained else retained
        other_item = self._to_approve_items(group, [other])[0]
        with patch("organizer.execution.is_symlink_or_junction", side_effect=lambda p, **kw: p == other):
            res_symlink_src = execute_duplicate_review_plan(
                DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=[other_item]),
                db_path=self.db_path,
                recent_buffer_seconds=0,
                desktop_dir_override=self.desktop_path,
            )
            self.assertEqual(res_symlink_src.completed_count, 0)
            self.assertEqual(res_symlink_src.skipped_count, 1)
            self.assertIn("symbolic links and junctions", res_symlink_src.operations[0].message.lower())

        # 13c: Symlink/junction Desktop or Desktop\Duplicates destination rejected
        with patch(
            "organizer.utils.is_symlink_or_junction",
            side_effect=lambda p, **kw: str(p) == str(Path(self.desktop_path).resolve()),
        ):
            with self.assertRaises(ValueError):
                resolve_windows_desktop_path(desktop_override=self.desktop_path)

        os.makedirs(self.desktop_duplicates, exist_ok=True)
        with patch(
            "organizer.utils.is_symlink_or_junction",
            side_effect=lambda p, **kw: str(p) == str(Path(self.desktop_duplicates).resolve()),
        ):
            with self.assertRaises(ValueError):
                preview_duplicate_review_plan(
                    DuplicateReviewPreviewRequest(folder_path=self.scan_root, selected_duplicates=[other_item]),
                    desktop_dir_override=self.desktop_path,
                )

        with patch(
            "organizer.execution.is_symlink_or_junction",
            side_effect=lambda p, **kw: str(p) == str(Path(self.desktop_duplicates).resolve()),
        ):
            res_symlink_dest = execute_duplicate_review_plan(
                DuplicateReviewExecuteRequest(folder_path=self.scan_root, approved_duplicates=[other_item]),
                db_path=self.db_path,
                recent_buffer_seconds=0,
                desktop_dir_override=self.desktop_path,
            )
            self.assertEqual(res_symlink_dest.completed_count, 0)
            self.assertEqual(res_symlink_dest.failed_count, 1)
            self.assertIn("symlink or junction", res_symlink_dest.operations[0].message.lower())


if __name__ == "__main__":
    unittest.main()
