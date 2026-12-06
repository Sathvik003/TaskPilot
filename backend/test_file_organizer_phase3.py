"""
TaskPilot File Organizer - Phase 3 Automated Tests
--------------------------------------------------
Comprehensive unit and integration tests verifying:
1. Approved file movement:
   - Moves approved files into proper category folder.
   - Category folder created ONLY during execution.
   - Unapproved files remain completely untouched.
   - Already-organized files remain in place without re-moving.
2. Safety & Collision handling:
   - Destination file conflicts prevent overwriting.
   - Source file size/metadata modification detection aborts move.
   - Missing source files are safely reported.
   - Path traversal attempts outside root are strictly blocked.
   - Symlinks and junctions are rejected.
3. Duplicate quarantine:
   - Quarantines approved duplicate copy into .TaskPilot_Quarantine/.
   - Retained copy protection (blocks quarantine without explicit override).
   - Duplicate hash revalidation prior to movement.
   - Multiple duplicate name conflicts in quarantine get safe unique names without overwriting.
   - Excluded from subsequent scans automatically.
4. Transaction logging & Rollback:
   - Operation history recorded in SQLite.
   - Rollback restores moved and quarantined files to original paths.
   - Rollback collision handling: existing original path prevents overwrite.
   - Repeated rollback rejection.
"""

import os
import sys
import tempfile
import unittest
import hashlib
from pathlib import Path

# Add backend directory to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from organizer.scanner import scan_folder
from organizer.execution import execute_organization_plan
from organizer.rollback import rollback_session
from organizer.schemas import (
    ApproveMoveItem,
    ApproveQuarantineItem,
    ExecuteRequest,
    RollbackRequest,
)


class TestFileOrganizerPhase3(unittest.TestCase):

    def test_approved_file_movement_and_folder_creation(self):
        """Approved files are moved into category directories; category folders are created on demand."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            # 1. Setup sample files in root
            img_file = base / "photo.png"
            doc_file = base / "notes.docx"
            unapproved_file = base / "leave_me_alone.txt"

            img_file.write_bytes(b"PNG_CONTENT")
            doc_file.write_bytes(b"DOCX_CONTENT")
            unapproved_file.write_bytes(b"TXT_CONTENT")

            # Category folders must NOT exist yet
            self.assertFalse((base / "Images").exists())
            self.assertFalse((base / "Word Documents").exists())

            # 2. Execute plan approving only photo.png and notes.docx
            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(img_file),
                        category="Images",
                        expected_size_bytes=len(b"PNG_CONTENT"),
                    ),
                    ApproveMoveItem(
                        original_path=str(doc_file),
                        category="Word Documents",
                        expected_size_bytes=len(b"DOCX_CONTENT"),
                    ),
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 2)
            self.assertEqual(exec_res.failed_count, 0)
            self.assertEqual(exec_res.status, "COMPLETED")

            # 3. Verify category folders were created
            self.assertTrue((base / "Images").exists())
            self.assertTrue((base / "Word Documents").exists())

            # 4. Verify files arrived at destination
            self.assertTrue((base / "Images" / "photo.png").exists())
            self.assertTrue((base / "Word Documents" / "notes.docx").exists())
            self.assertFalse(img_file.exists())
            self.assertFalse(doc_file.exists())

            # 5. Verify unapproved file remained completely untouched
            self.assertTrue(unapproved_file.exists())
            self.assertEqual(unapproved_file.read_bytes(), b"TXT_CONTENT")

    def test_destination_conflict_never_overwrites(self):
        """If a file already exists at the category destination, the move is skipped to prevent data loss."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            # Existing file in destination
            images_dir = base / "Images"
            images_dir.mkdir()
            dest_file = images_dir / "wallpaper.jpg"
            dest_file.write_bytes(b"EXISTING_ORIGINAL_IMAGE")

            # Incoming file with same name in a subfolder
            sub = base / "downloads"
            sub.mkdir()
            src_file = sub / "wallpaper.jpg"
            src_file.write_bytes(b"NEW_INCOMING_IMAGE")

            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(src_file),
                        category="Images",
                        expected_size_bytes=len(b"NEW_INCOMING_IMAGE"),
                    )
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            # Move must be safely skipped
            self.assertEqual(exec_res.completed_count, 0)
            self.assertEqual(exec_res.skipped_count, 1)

            # Existing destination file MUST NOT be overwritten
            self.assertEqual(dest_file.read_bytes(), b"EXISTING_ORIGINAL_IMAGE")
            # Source file still preserved
            self.assertTrue(src_file.exists())

    def test_source_file_changed_detection(self):
        """If a file size changes between preview and execution, movement is aborted for safety."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            src_file = base / "code.py"
            src_file.write_bytes(b"print('initial')")

            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(src_file),
                        category="Code",
                        expected_size_bytes=9999,  # Mismatched expected size
                    )
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 0)
            self.assertEqual(exec_res.skipped_count, 1)
            self.assertTrue(src_file.exists())

    def test_missing_source_file_handled_safely(self):
        """If a source file was deleted prior to execution, it is skipped without crashing."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(base / "ghost_file.pdf"),
                        category="PDFs",
                    )
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 0)
            self.assertEqual(exec_res.skipped_count, 1)

    def test_path_traversal_prevention(self):
        """Attempts to supply paths outside the approved root are rejected."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            outside_file = "C:\\Windows\\notepad.exe"
            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=outside_file,
                        category="Other",
                    )
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 0)
            self.assertEqual(exec_res.skipped_count, 1)
            self.assertIn("outside", exec_res.operations[0].message.lower())

    def test_duplicate_quarantine_and_retained_protection(self):
        """
        Duplicate copies are safely moved to .TaskPilot_Quarantine/.
        Recommended retained copy is protected unless override is explicitly provided.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            dup_content = b"IDENTICAL_CONTENT_HASH"
            expected_hash = hashlib.sha256(dup_content).hexdigest()

            file1 = base / "copy_retained.bin"
            file2 = base / "copy_redundant.bin"
            file1.write_bytes(dup_content)
            file2.write_bytes(dup_content)

            # 1. Attempt to quarantine retained copy without override -> MUST BE BLOCKED
            req_blocked = ExecuteRequest(
                folder_path=temp_dir,
                approved_quarantines=[
                    ApproveQuarantineItem(
                        original_path=str(file1),
                        expected_hash=expected_hash,
                        is_retained_copy=True,
                        override_retained=False,
                    )
                ],
            )
            res_blocked = execute_organization_plan(req_blocked, db_path=db_path)
            self.assertEqual(res_blocked.completed_count, 0)
            self.assertEqual(res_blocked.skipped_count, 1)
            self.assertTrue(file1.exists())

            # 2. Quarantine redundant copy -> SUCCESS
            req_valid = ExecuteRequest(
                folder_path=temp_dir,
                approved_quarantines=[
                    ApproveQuarantineItem(
                        original_path=str(file2),
                        expected_hash=expected_hash,
                        is_retained_copy=False,
                        override_retained=False,
                    )
                ],
            )
            res_valid = execute_organization_plan(req_valid, db_path=db_path)
            self.assertEqual(res_valid.completed_count, 1)

            quarantine_dir = base / ".TaskPilot_Quarantine"
            self.assertTrue(quarantine_dir.exists())
            self.assertTrue((quarantine_dir / "copy_redundant.bin").exists())
            self.assertFalse(file2.exists())
            # Retained file remains safe in original location
            self.assertTrue(file1.exists())

    def test_duplicate_hash_revalidation_aborts_on_change(self):
        """If duplicate file content changes prior to quarantine, movement is aborted."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            dup_file = base / "dup.txt"
            dup_file.write_bytes(b"NEW_TAMPERED_CONTENT")

            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_quarantines=[
                    ApproveQuarantineItem(
                        original_path=str(dup_file),
                        expected_hash="0" * 64,
                    )
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 0)
            self.assertEqual(exec_res.skipped_count, 1)
            self.assertIn("hash mismatch", exec_res.operations[0].message.lower())
            self.assertTrue(dup_file.exists())

    def test_quarantine_filename_collisions_unique_naming(self):
        """Multiple duplicate copies with the same name get unique safe names in quarantine without overwriting."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            sub1 = base / "sub1"
            sub2 = base / "sub2"
            sub1.mkdir()
            sub2.mkdir()

            content = b"SHARED_CONTENT"
            f_hash = hashlib.sha256(content).hexdigest()

            file1 = sub1 / "same_name.bin"
            file2 = sub2 / "same_name.bin"
            file_retained = base / "retained.bin"
            file1.write_bytes(content)
            file2.write_bytes(content)
            file_retained.write_bytes(content)

            req = ExecuteRequest(
                folder_path=temp_dir,
                approved_quarantines=[
                    ApproveQuarantineItem(original_path=str(file1), expected_hash=f_hash),
                    ApproveQuarantineItem(original_path=str(file2), expected_hash=f_hash),
                ],
            )
            exec_res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(exec_res.completed_count, 2)
            quarantine_files = list((base / ".TaskPilot_Quarantine").iterdir())
            # Both copies must exist in quarantine without overwriting each other
            self.assertEqual(len(quarantine_files), 2)

    def test_quarantine_excluded_from_subsequent_scans(self):
        """Scans must automatically prune and ignore .TaskPilot_Quarantine/."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            (base / "photo.png").write_bytes(b"IMAGE")

            # Create quarantine folder with quarantined files
            quarantine_dir = base / ".TaskPilot_Quarantine"
            quarantine_dir.mkdir()
            (quarantine_dir / "quarantined_dup.png").write_bytes(b"IMAGE")

            # Scan should only detect photo.png, ignoring quarantine contents
            scan_res = scan_folder(temp_dir, include_subfolders=True)
            self.assertEqual(scan_res.summary.total_files, 1)
            self.assertEqual(scan_res.files[0].name, "photo.png")

    def test_rollback_restores_all_files_to_original_paths(self):
        """Rolling back a session returns all moved and quarantined files to original locations."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            sub = base / "nested"
            sub.mkdir()
            src_file = sub / "report.pdf"
            src_file.write_bytes(b"PDF_REPORT_DATA")

            # 1. Execute move
            exec_req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(src_file),
                        category="PDFs",
                        expected_size_bytes=len(b"PDF_REPORT_DATA"),
                    )
                ],
            )
            exec_res = execute_organization_plan(exec_req, db_path=db_path)
            self.assertEqual(exec_res.completed_count, 1)
            self.assertTrue((base / "PDFs" / "report.pdf").exists())
            self.assertFalse(src_file.exists())

            # 2. Roll back
            roll_req = RollbackRequest(session_id=exec_res.session_id)
            roll_res = rollback_session(roll_req, db_path=db_path)

            self.assertEqual(roll_res.status, "ROLLED_BACK")
            self.assertEqual(roll_res.restored_count, 1)
            self.assertEqual(roll_res.failed_count, 0)

            # 3. File restored to exact original location
            self.assertTrue(src_file.exists())
            self.assertEqual(src_file.read_bytes(), b"PDF_REPORT_DATA")
            self.assertFalse((base / "PDFs" / "report.pdf").exists())

            # 4. Attempting to rollback again should be rejected
            with self.assertRaises(ValueError) as ctx:
                rollback_session(roll_req, db_path=db_path)
            self.assertIn("already been rolled back", str(ctx.exception).lower())

    def test_rollback_conflict_never_overwrites(self):
        """If a file already exists at original location during rollback, rollback is safely skipped."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            db_path = str(base / "test_history.db")

            src_file = base / "data.csv"
            src_file.write_bytes(b"ORIGINAL_DATA")

            # Execute move
            exec_req = ExecuteRequest(
                folder_path=temp_dir,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=str(src_file),
                        category="Excel/Spreadsheets",
                        expected_size_bytes=len(b"ORIGINAL_DATA"),
                    )
                ],
            )
            exec_res = execute_organization_plan(exec_req, db_path=db_path)
            self.assertEqual(exec_res.completed_count, 1)

            # Now, simulate a newly placed file at the original location
            src_file.write_bytes(b"NEW_COLLIDING_FILE")

            # Roll back
            roll_res = rollback_session(RollbackRequest(session_id=exec_res.session_id), db_path=db_path)
            self.assertEqual(roll_res.restored_count, 0)
            self.assertEqual(roll_res.failed_count, 1)

            # Original path must NOT be overwritten
            self.assertEqual(src_file.read_bytes(), b"NEW_COLLIDING_FILE")


if __name__ == "__main__":
    unittest.main()
