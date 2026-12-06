import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

# Ensure backend directory is on sys.path for consistent imports
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from organizer.auth import get_auth_token, verify_auth_token
from organizer.duplicates import hash_file_sha256
from organizer.execution import (
    EMPTY_FILE_SHA256,
    execute_empty_review_plan,
    preview_empty_review_plan,
)
from organizer.history import get_session, init_db
from organizer.rollback import rollback_session
from organizer.router import (
    execute_empty_review,
    preview_empty_review,
    rollback_session_endpoint,
    router,
)
from organizer.scanner import scan_folder
from organizer.schemas import (
    ApproveEmptyFileItem,
    ApproveEmptyFolderItem,
    EmptyReviewExecuteRequest,
    EmptyReviewPreviewRequest,
    RollbackRequest,
)
from organizer.utils import (
    get_empty_files_dir,
    get_empty_folders_dir,
    get_empty_section_dir,
    resolve_windows_desktop_path,
)


class TestEmptySection(unittest.TestCase):
    """Isolated synthetic tests for empty files & empty folders detection, staging on Desktop, and rollback."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name).resolve()
        self.scan_root = str(self.base_path / "ScannedFolder")
        self.desktop_path = str(self.base_path / "MockOneDriveDesktop")
        self.empty_section_dir = str(Path(self.desktop_path) / "Empty Section")
        self.empty_files_dir = str(Path(self.empty_section_dir) / "Empty Files")
        self.empty_folders_dir = str(Path(self.empty_section_dir) / "Empty Folders")
        os.makedirs(self.scan_root, exist_ok=True)
        os.makedirs(self.desktop_path, exist_ok=True)
        self.db_path = str(self.base_path / "test_empty_history.db")
        init_db(db_path=self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_file(self, rel_path: str, content: bytes = b"", base: str | None = None) -> str:
        root = base or self.scan_root
        full_path = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(content)
        return str(Path(full_path).resolve())

    def _create_dir(self, rel_path: str, base: str | None = None) -> str:
        root = base or self.scan_root
        full_path = os.path.join(root, rel_path)
        os.makedirs(full_path, exist_ok=True)
        return str(Path(full_path).resolve())

    # 1. Zero-byte files with different extensions kept separate from SHA-256 duplicate groups
    def test_01_zero_byte_files_different_extensions_and_isolation(self):
        f_txt = self._create_file("empty.txt", b"")
        f_pdf = self._create_file("sub/doc.pdf", b"")
        f_bin = self._create_file("deep/nested/raw.bin", b"")
        f_noext = self._create_file("README_EMPTY", b"")

        scan = scan_folder(
            self.scan_root,
            include_subfolders=True,
            detect_duplicates=True,
            recent_buffer_seconds=0,
        )

        # Must NEVER be mixed into SHA-256 duplicate groups
        self.assertEqual(scan.duplicates.total_duplicate_groups, 0)
        self.assertEqual(scan.duplicates.excluded_empty_files_count, 4)

        self.assertIsNotNone(scan.empty_items)
        self.assertEqual(scan.empty_items.total_empty_files, 4)
        self.assertEqual(scan.empty_items.total_empty_folders, 0)
        found_paths = {item.path for item in scan.empty_items.empty_files}
        self.assertEqual(found_paths, {f_txt, f_pdf, f_bin, f_noext})

        # Preview & move only selected 0-byte files to Empty Section/Empty Files
        items = [
            ApproveEmptyFileItem(
                original_path=ef.path,
                expected_size_bytes=0,
                expected_modified_date=ef.modified_date,
            )
            for ef in scan.empty_items.empty_files
        ]
        preview = preview_empty_review_plan(
            EmptyReviewPreviewRequest(folder_path=self.scan_root, selected_empty_files=items),
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(preview.empty_section_path, self.empty_section_dir)
        self.assertEqual(preview.empty_files_dir, self.empty_files_dir)
        self.assertEqual(preview.eligible_files_count, 4)

        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(folder_path=self.scan_root, approved_empty_files=items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res.status, "COMPLETED")
        self.assertEqual(res.completed_count, 4)
        self.assertFalse(os.path.exists(os.path.join(self.scan_root, "Empty Section")))
        self.assertFalse(os.path.exists(os.path.join(self.scan_root, "Duplicates")))
        self.assertFalse(
            os.path.exists(os.path.join(self.desktop_path, "Duplicates", "Empty Section"))
        )
        self.assertEqual(
            sorted(os.listdir(self.empty_files_dir)),
            ["README_EMPTY", "doc.pdf", "empty.txt", "raw.bin"],
        )

    # 2. Nested empty folders detected cleanly across levels
    def test_02_nested_empty_folders_detection_and_move(self):
        d_outer = self._create_dir("outer_empty")
        d_inner = self._create_dir("outer_empty/inner_empty")
        d_leaf = self._create_dir("standalone_empty")
        # Mixed folder with a file + an empty sibling dir: mixed is NOT empty, sibling IS empty
        self._create_file("mixed/keep.txt", b"important content")
        d_mixed_child = self._create_dir("mixed/empty_child")

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        found_dirs = {d.path: d for d in scan.empty_items.empty_folders}

        self.assertEqual(set(found_dirs.keys()), {d_outer, d_inner, d_leaf, d_mixed_child})
        self.assertTrue(found_dirs[d_outer].is_nested_parent)
        self.assertEqual(found_dirs[d_outer].empty_subfolder_count, 1)
        self.assertFalse(found_dirs[d_inner].is_nested_parent)

        # Verify scan_root and 'mixed' itself are NEVER included
        self.assertNotIn(self.scan_root, found_dirs)
        self.assertNotIn(str(Path(self.scan_root) / "mixed"), found_dirs)

        folder_items = [
            ApproveEmptyFolderItem(original_path=d.path, relative_path=d.relative_path)
            for d in scan.empty_items.empty_folders
        ]
        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(folder_path=self.scan_root, approved_empty_folders=folder_items),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res.status, "COMPLETED")
        self.assertEqual(res.completed_count, 4)
        self.assertEqual(
            sorted(os.listdir(self.empty_folders_dir)),
            ["empty_child", "inner_empty", "outer_empty", "standalone_empty"],
        )
        self.assertTrue(os.path.exists(os.path.join(self.scan_root, "mixed", "keep.txt")))

    # 3. Non-empty files and non-empty / system-file folders strictly excluded
    def test_03_non_empty_files_and_folders_strictly_excluded(self):
        non_empty = self._create_file("important.txt", b"Do not move me")
        dir_with_file = os.path.dirname(self._create_file("project/src.py", b"print(1)"))
        dir_with_sys = os.path.dirname(self._create_file("shell_dir/desktop.ini", b"[.ShellClassInfo]"))
        dir_with_zero_file = os.path.dirname(self._create_file("holds_zero/z.txt", b""))

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        self.assertEqual(scan.empty_items.total_empty_files, 1)
        self.assertEqual(scan.empty_items.total_empty_folders, 0)
        self.assertGreaterEqual(scan.empty_items.skipped_protected_count, 1)

        # Forged execution attempt targeting non-empty file and folders containing files must skip safely
        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_empty_files=[ApproveEmptyFileItem(original_path=non_empty, expected_size_bytes=0)],
                approved_empty_folders=[
                    ApproveEmptyFolderItem(original_path=dir_with_file),
                    ApproveEmptyFolderItem(original_path=dir_with_sys),
                    ApproveEmptyFolderItem(original_path=dir_with_zero_file),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 4)
        self.assertTrue(os.path.exists(non_empty))
        self.assertTrue(os.path.exists(os.path.join(dir_with_file, "src.py")))
        self.assertTrue(os.path.exists(os.path.join(dir_with_sys, "desktop.ini")))
        self.assertTrue(os.path.exists(os.path.join(dir_with_zero_file, "z.txt")))

    # 4 & 5. Same-named empty files & folders across dirs + pre-existing Desktop Empty Section collisions
    def test_04_same_name_and_existing_destination_collisions_prevent_overwrites(self):
        # Pre-populate existing file & folder in Desktop\Empty Section
        existing_file = self._create_file("blank.txt", b"pre-existing", base=self.empty_files_dir)
        existing_dir = self._create_dir("cache", base=self.empty_folders_dir)

        f1 = self._create_file("a/blank.txt", b"")
        f2 = self._create_file("b/blank.txt", b"")
        d1 = self._create_dir("one/cache")
        d2 = self._create_dir("two/cache")

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        file_items = [ApproveEmptyFileItem(original_path=p) for p in (f1, f2)]
        folder_items = [ApproveEmptyFolderItem(original_path=p) for p in (d1, d2)]

        preview = preview_empty_review_plan(
            EmptyReviewPreviewRequest(
                folder_path=self.scan_root,
                selected_empty_files=file_items,
                selected_empty_folders=folder_items,
            ),
            desktop_dir_override=self.desktop_path,
        )
        file_dests = [os.path.basename(e.proposed_destination_path) for e in preview.entries if e.item_type == "EMPTY_FILE"]
        folder_dests = [os.path.basename(e.proposed_destination_path) for e in preview.entries if e.item_type == "EMPTY_FOLDER"]
        self.assertEqual(file_dests, ["blank_dup_1.txt", "blank_dup_2.txt"])
        self.assertEqual(folder_dests, ["cache_dup_1", "cache_dup_2"])

        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_empty_files=file_items,
                approved_empty_folders=folder_items,
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res.completed_count, 4)
        self.assertTrue(os.path.isdir(existing_dir))
        with open(existing_file, "rb") as f:
            self.assertEqual(f.read(), b"pre-existing")
        self.assertEqual(
            sorted(os.listdir(self.empty_files_dir)),
            ["blank.txt", "blank_dup_1.txt", "blank_dup_2.txt"],
        )
        self.assertEqual(
            sorted(os.listdir(self.empty_folders_dir)),
            ["cache", "cache_dup_1", "cache_dup_2"],
        )

    # 6. Files or folders modified after preview safely skipped
    def test_05_modified_files_or_folders_after_preview_skipped(self):
        ef = self._create_file("zero.txt", b"")
        ed = self._create_dir("was_empty")

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        file_items = [
            ApproveEmptyFileItem(
                original_path=scan.empty_items.empty_files[0].path,
                expected_size_bytes=0,
                expected_modified_date=scan.empty_items.empty_files[0].modified_date,
            )
        ]
        folder_items = [ApproveEmptyFolderItem(original_path=ed, relative_path="was_empty")]

        preview = preview_empty_review_plan(
            EmptyReviewPreviewRequest(
                folder_path=self.scan_root,
                selected_empty_files=file_items,
                selected_empty_folders=folder_items,
            ),
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(preview.eligible_moves_count, 2)

        # Mutate both after preview: write content to zero.txt, add a file into was_empty
        with open(ef, "wb") as f:
            f.write(b"important new text")
        self._create_file("was_empty/new_file.txt", b"important")

        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_empty_files=file_items,
                approved_empty_folders=folder_items,
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 2)
        self.assertTrue(os.path.exists(ef))
        self.assertTrue(os.path.exists(os.path.join(ed, "new_file.txt")))
        self.assertFalse(os.path.exists(self.empty_section_dir))

    # 7 & 8. Protected dirs, scan_root protection, and symlinks/junctions safeguards
    def test_06_protected_directories_and_symlink_junction_safeguards(self):
        self._create_dir(".git")
        self._create_dir("node_modules")
        self._create_dir(".taskpilot_quarantine")
        ef = self._create_file("valid_zero.txt", b"")
        ed = self._create_dir("valid_empty")

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        # Protected folders must never appear in empty_folders
        self.assertEqual([d.path for d in scan.empty_items.empty_folders], [ed])

        # Attempting to pass scan_root or .git directly must be rejected cleanly
        res_protected = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_empty_folders=[
                    ApproveEmptyFolderItem(original_path=self.scan_root),
                    ApproveEmptyFolderItem(original_path=os.path.join(self.scan_root, ".git")),
                    ApproveEmptyFolderItem(original_path=os.path.join(self.scan_root, "node_modules")),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(res_protected.completed_count, 0)
        self.assertEqual(res_protected.skipped_count, 3)

        # Symlink/junction checks on source file, source folder, and Empty Section destination
        with patch("organizer.execution.is_symlink_or_junction", side_effect=lambda p, **kw: p == ef):
            res_sym_file = execute_empty_review_plan(
                EmptyReviewExecuteRequest(
                    folder_path=self.scan_root,
                    approved_empty_files=[ApproveEmptyFileItem(original_path=ef)],
                ),
                db_path=self.db_path,
                recent_buffer_seconds=0,
                desktop_dir_override=self.desktop_path,
            )
            self.assertEqual(res_sym_file.completed_count, 0)
            self.assertEqual(res_sym_file.skipped_count, 1)

        with patch("organizer.execution.is_symlink_or_junction", side_effect=lambda p, **kw: p == ed):
            res_sym_dir = execute_empty_review_plan(
                EmptyReviewExecuteRequest(
                    folder_path=self.scan_root,
                    approved_empty_folders=[ApproveEmptyFolderItem(original_path=ed)],
                ),
                db_path=self.db_path,
                recent_buffer_seconds=0,
                desktop_dir_override=self.desktop_path,
            )
            self.assertEqual(res_sym_dir.completed_count, 0)
            self.assertEqual(res_sym_dir.skipped_count, 1)

        os.makedirs(self.empty_section_dir, exist_ok=True)
        with patch(
            "organizer.utils.is_symlink_or_junction",
            side_effect=lambda p, **kw: str(p) == str(Path(self.empty_section_dir).resolve()),
        ):
            with self.assertRaises(ValueError):
                get_empty_section_dir(desktop_override=self.desktop_path)

    # 9. Full rollback restores exact zero-byte files and nested empty directory structures
    def test_07_rollback_restores_exact_files_and_nested_empty_folders(self):
        ef1 = self._create_file("a/notes.txt", b"")
        ef2 = self._create_file("b/notes.txt", b"")
        ed_outer = self._create_dir("tree/empty_outer")
        ed_inner = self._create_dir("tree/empty_outer/empty_inner")

        scan = scan_folder(self.scan_root, include_subfolders=True, recent_buffer_seconds=0)
        file_items = [
            ApproveEmptyFileItem(original_path=ef.path, expected_modified_date=ef.modified_date)
            for ef in scan.empty_items.empty_files
        ]
        folder_items = [
            ApproveEmptyFolderItem(original_path=ed.path, relative_path=ed.relative_path)
            for ed in scan.empty_items.empty_folders
        ]

        exec_res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.scan_root,
                approved_empty_files=file_items,
                approved_empty_folders=folder_items,
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(exec_res.status, "COMPLETED")
        self.assertEqual(exec_res.completed_count, 5)

        session = get_session(exec_res.session_id, db_path=self.db_path)
        meta = json.loads(session["summary_json"])
        self.assertEqual(meta["operation_type"], "EMPTY_SECTION_MOVE")

        for gone in (ef1, ef2, str(Path(self.scan_root) / "tree"), ed_outer, ed_inner):
            self.assertFalse(os.path.exists(gone))

        # Rollback back to exact original nested locations
        rb_res = rollback_session(
            RollbackRequest(session_id=exec_res.session_id),
            db_path=self.db_path,
            desktop_dir_override=self.desktop_path,
        )
        self.assertEqual(rb_res.status, "ROLLED_BACK")
        self.assertEqual(rb_res.restored_count, 5)
        self.assertEqual(rb_res.failed_count, 0)

        for ef in (ef1, ef2):
            self.assertTrue(os.path.isfile(ef))
            self.assertEqual(os.stat(ef).st_size, 0)
            self.assertEqual(hash_file_sha256(ef), EMPTY_FILE_SHA256)
        self.assertTrue(os.path.isdir(ed_outer))
        self.assertTrue(os.path.isdir(ed_inner))

        # Already rolled back session cannot roll back again
        with self.assertRaises(ValueError):
            rollback_session(
                RollbackRequest(session_id=exec_res.session_id),
                db_path=self.db_path,
                desktop_dir_override=self.desktop_path,
            )

    # 10. Desktop path resolution & Router Auth Token integration
    def test_08_desktop_resolution_and_api_endpoints_with_auth(self):
        redirected_desktop = str(self.base_path / "OneDrive" / "Documents" / "Desktop")
        os.makedirs(redirected_desktop, exist_ok=True)
        with patch("organizer.utils._query_windows_shell_desktop", return_value=redirected_desktop):
            self.assertEqual(
                get_empty_section_dir(),
                str((Path(redirected_desktop) / "Empty Section").resolve()),
            )
            self.assertEqual(
                get_empty_files_dir(),
                str((Path(redirected_desktop) / "Empty Section" / "Empty Files").resolve()),
            )
            self.assertEqual(
                get_empty_folders_dir(),
                str((Path(redirected_desktop) / "Empty Section" / "Empty Folders").resolve()),
            )

        # Read-only check of real host Desktop resolution
        real_desktop = resolve_windows_desktop_path()
        self.assertTrue(real_desktop.exists() and real_desktop.is_dir())

        # API router dependency & endpoint test using isolated TASKPILOT_DB_PATH & mocked shell Desktop
        ef = self._create_file("api_empty.txt", b"")
        ed = self._create_dir("api_empty_dir")

        exec_routes = [r for r in router.routes if getattr(r, "path", "") == "/review-empty/execute"]
        self.assertTrue(len(exec_routes) > 0)
        dep_calls = [d.call for d in exec_routes[0].dependant.dependencies]
        self.assertIn(verify_auth_token, dep_calls)

        with self.assertRaises(HTTPException) as cm_unauth:
            verify_auth_token(None)
        self.assertEqual(cm_unauth.exception.status_code, 401)

        with patch.dict(os.environ, {"TASKPILOT_DB_PATH": self.db_path}):
            with patch("organizer.utils._query_windows_shell_desktop", return_value=self.desktop_path):
                prev_resp = preview_empty_review(
                    EmptyReviewPreviewRequest(
                        folder_path=self.scan_root,
                        selected_empty_files=[ApproveEmptyFileItem(original_path=ef, expected_size_bytes=0)],
                        selected_empty_folders=[ApproveEmptyFolderItem(original_path=ed)],
                    )
                )
                self.assertEqual(prev_resp.empty_section_path, self.empty_section_dir)
                self.assertEqual(prev_resp.eligible_moves_count, 2)

                token = get_auth_token()
                verified_token = verify_auth_token(token)
                exec_resp = execute_empty_review(
                    EmptyReviewExecuteRequest(
                        folder_path=self.scan_root,
                        approved_empty_files=[ApproveEmptyFileItem(original_path=ef, expected_size_bytes=0)],
                        approved_empty_folders=[ApproveEmptyFolderItem(original_path=ed)],
                    ),
                    _token=verified_token,
                )
                self.assertEqual(exec_resp.completed_count, 2)

                rb_resp = rollback_session_endpoint(
                    RollbackRequest(session_id=exec_resp.session_id),
                    _token=verified_token,
                )
                self.assertEqual(rb_resp.status, "ROLLED_BACK")
                self.assertTrue(os.path.isfile(ef))
                self.assertTrue(os.path.isdir(ed))
                self.assertFalse(
                    os.path.exists(os.path.join(self.desktop_path, "Duplicates", "Empty Section"))
                )


if __name__ == "__main__":
    unittest.main()
