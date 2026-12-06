"""
TaskPilot Phase 3 - Safety Remediation Test Suite (Batch 2)
-----------------------------------------------------------
Validates:
1. Rollback path containment: Rejects paths outside session root.
2. Rollback symlink protection: Rejects symbolic links.
3. Manipulated SQLite path records rejected safely.
4. Frontend payload cannot bypass duplicate-retention enforcement.
5. Backend refuses to quarantine every verified copy of a duplicate group.
6. Explicit override is independently validated.
7. Missing expected_hash is rejected.
8. Malformed expected_hash is rejected.
9. File modification after preview is detected.
10. Valid hash permits a legitimate quarantine operation.
11. Invalid quarantine directory names are rejected.
12. Category-name collisions with quarantine directory names are rejected.
13. Category-moved file hash is recorded in SQLite.
14. Rollback refuses to restore modified files when hash verification is available.
15. Rollback preserves existing destination occupants.
"""

import os
import sys
import tempfile
import hashlib
import unittest
from pydantic import ValidationError

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from organizer.history import (
    save_session,
    save_operation_records,
    get_session_records,
)
from organizer.utils import (
    validate_quarantine_folder_name,
)
from organizer.execution import execute_organization_plan
from organizer.rollback import rollback_session
from organizer.schemas import (
    ExecuteRequest,
    ApproveMoveItem,
    ApproveQuarantineItem,
    RollbackRequest,
)


class TestSafetyRemediationBatch2(unittest.TestCase):
    """
    Test suite covering all 15 requirements of Safety Remediation Batch 2.
    """

    # ─────────────────────────────────────────────────────────────────
    # Requirement 1: Rollback rejects paths outside session root
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_rejects_paths_outside_session_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            outside = os.path.join(td, "outside_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)
            os.makedirs(outside, exist_ok=True)

            outside_file = os.path.join(outside, "sensitive.txt")
            with open(outside_file, "w") as f:
                f.write("outside data")

            # Fake a session where destination_path is outside root
            session_id = "test-session-out-of-bounds"
            save_session(
                session_id=session_id,
                root_path=root,
                status="COMPLETED",
                total_requested=1,
                completed_count=1,
                skipped_count=0,
                failed_count=0,
                db_path=db_path,
            )
            save_operation_records(
                [
                    {
                        "session_id": session_id,
                        "timestamp": "2026-11-26T12:00:00",
                        "original_path": os.path.join(root, "restored.txt"),
                        "destination_path": outside_file,  # Outside session root!
                        "operation_type": "ORGANIZE_MOVE",
                        "file_size_bytes": len("outside data"),
                        "sha256_hash": hashlib.sha256(b"outside data").hexdigest(),
                        "status": "COMPLETED",
                        "error_message": None,
                        "rolled_back": 0,
                    }
                ],
                db_path=db_path,
            )

            res = rollback_session(RollbackRequest(session_id=session_id), db_path=db_path)
            self.assertEqual(res.restored_count, 0)
            self.assertEqual(res.failed_count, 1)
            self.assertIn("Security violation", res.operations[0].message)
            self.assertIn("outside the session root", res.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # Requirement 2: Rollback rejects symlinks
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            real_file = os.path.join(root, "real.txt")
            link_file = os.path.join(root, "Images", "link.txt")
            os.makedirs(os.path.dirname(link_file), exist_ok=True)
            with open(real_file, "w") as f:
                f.write("symlink target")

            try:
                os.symlink(real_file, link_file)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not permitted in this execution environment.")

            session_id = "test-session-symlink"
            save_session(
                session_id=session_id,
                root_path=root,
                status="COMPLETED",
                total_requested=1,
                completed_count=1,
                skipped_count=0,
                failed_count=0,
                db_path=db_path,
            )
            save_operation_records(
                [
                    {
                        "session_id": session_id,
                        "timestamp": "2026-11-26T12:00:00",
                        "original_path": os.path.join(root, "original.txt"),
                        "destination_path": link_file,
                        "operation_type": "ORGANIZE_MOVE",
                        "file_size_bytes": 10,
                        "sha256_hash": None,
                        "status": "COMPLETED",
                        "error_message": None,
                        "rolled_back": 0,
                    }
                ],
                db_path=db_path,
            )

            res = rollback_session(RollbackRequest(session_id=session_id), db_path=db_path)
            self.assertEqual(res.restored_count, 0)
            self.assertEqual(res.failed_count, 1)
            self.assertIn("symbolic links cannot be restored", res.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # Requirement 3: Manipulated SQLite path records rejected safely
    # ─────────────────────────────────────────────────────────────────
    def test_manipulated_sqlite_path_records_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            session_id = "test-session-traversal"
            save_session(
                session_id=session_id,
                root_path=root,
                status="COMPLETED",
                total_requested=1,
                completed_count=1,
                skipped_count=0,
                failed_count=0,
                db_path=db_path,
            )
            # Inject a path with dot-dot directory traversal attempting escape
            save_operation_records(
                [
                    {
                        "session_id": session_id,
                        "timestamp": "2026-11-26T12:00:00",
                        "original_path": os.path.join(root, "..", "..", "system_escape.txt"),
                        "destination_path": os.path.join(root, "Images", "file.png"),
                        "operation_type": "ORGANIZE_MOVE",
                        "file_size_bytes": 10,
                        "sha256_hash": None,
                        "status": "COMPLETED",
                        "error_message": None,
                        "rolled_back": 0,
                    }
                ],
                db_path=db_path,
            )

            res = rollback_session(RollbackRequest(session_id=session_id), db_path=db_path)
            self.assertEqual(res.restored_count, 0)
            self.assertEqual(res.failed_count, 1)
            self.assertIn("Security violation", res.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # Requirement 4 & 5: Backend duplicate retention invariant
    # ─────────────────────────────────────────────────────────────────
    def test_frontend_payload_cannot_bypass_duplicate_retention(self):
        """Even if frontend sets is_retained_copy=False and override_retained=True, backend stops all copies from being quarantined."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            content = b"DUPLICATE_GROUP_SECRET"
            f_hash = hashlib.sha256(content).hexdigest()

            file1 = os.path.join(root, "dup1.bin")
            file2 = os.path.join(root, "dup2.bin")
            with open(file1, "wb") as f: f.write(content)
            with open(file2, "wb") as f: f.write(content)

            # Malicious/buggy request: Attempts to quarantine BOTH copies with manipulated frontend booleans
            req = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(
                        original_path=file1,
                        expected_hash=f_hash,
                        is_retained_copy=False,  # Falsely claims not retained
                        override_retained=True,
                    ),
                    ApproveQuarantineItem(
                        original_path=file2,
                        expected_hash=f_hash,
                        is_retained_copy=False,  # Falsely claims not retained
                        override_retained=True,
                    ),
                ],
            )

            res = execute_organization_plan(req, db_path=db_path)

            # Invariant must hold: 0 completed, both skipped!
            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.skipped_count, 2)
            self.assertIn("Duplicate retention invariant", res.operations[0].message)
            # Files remain safely in root
            self.assertTrue(os.path.isfile(file1))
            self.assertTrue(os.path.isfile(file2))

    def test_backend_refuses_to_quarantine_every_copy_of_duplicate_group(self):
        """Backend refuses to quarantine every copy of a duplicate group when 0 copies remain."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            content = b"TRIPLE_COPY_DATA"
            f_hash = hashlib.sha256(content).hexdigest()

            f1 = os.path.join(root, "c1.txt")
            f2 = os.path.join(root, "c2.txt")
            f3 = os.path.join(root, "c3.txt")
            for p in (f1, f2, f3):
                with open(p, "wb") as f: f.write(content)

            # Request to quarantine all 3 copies
            req = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(original_path=f1, expected_hash=f_hash),
                    ApproveQuarantineItem(original_path=f2, expected_hash=f_hash),
                    ApproveQuarantineItem(original_path=f3, expected_hash=f_hash),
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.skipped_count, 3)
            self.assertTrue(os.path.isfile(f1))
            self.assertTrue(os.path.isfile(f2))
            self.assertTrue(os.path.isfile(f3))

    # ─────────────────────────────────────────────────────────────────
    # Requirement 6: Explicit override is independently validated
    # ─────────────────────────────────────────────────────────────────
    def test_explicit_override_independently_validated(self):
        """Quarantining all copies is ONLY permitted when the explicit confirmation token matches."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            content = b"OVERRIDE_GROUP"
            f_hash = hashlib.sha256(content).hexdigest()

            f1 = os.path.join(root, "ov1.txt")
            f2 = os.path.join(root, "ov2.txt")
            with open(f1, "wb") as f: f.write(content)
            with open(f2, "wb") as f: f.write(content)

            # 1. Invalid/trivial token -> REJECTED
            req_bad = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(original_path=f1, expected_hash=f_hash),
                    ApproveQuarantineItem(original_path=f2, expected_hash=f_hash),
                ],
                quarantine_all_override_confirmation="yes_please",
            )
            res_bad = execute_organization_plan(req_bad, db_path=db_path)
            self.assertEqual(res_bad.completed_count, 0)

            # 2. Exact valid token -> PERMITTED
            req_good = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(original_path=f1, expected_hash=f_hash),
                    ApproveQuarantineItem(original_path=f2, expected_hash=f_hash),
                ],
                quarantine_all_override_confirmation=f"CONFIRM_QUARANTINE_ALL_{f_hash.upper()}",
            )
            res_good = execute_organization_plan(req_good, db_path=db_path)
            self.assertEqual(res_good.completed_count, 2)
            self.assertFalse(os.path.isfile(f1))
            self.assertFalse(os.path.isfile(f2))

    # ─────────────────────────────────────────────────────────────────
    # Requirement 7 & 8: Mandatory expected_hash and format validation
    # ─────────────────────────────────────────────────────────────────
    def test_missing_expected_hash_rejected(self):
        """Pydantic rejects ApproveQuarantineItem without expected_hash."""
        with self.assertRaises(ValidationError):
            ApproveQuarantineItem(
                original_path="C:\\test\\file.png",
                # expected_hash is omitted
            )

    def test_malformed_expected_hash_rejected(self):
        """Pydantic rejects non-hex or invalid-length hashes."""
        # Too short (32 chars)
        with self.assertRaises(ValidationError):
            ApproveQuarantineItem(
                original_path="C:\\test\\file.png",
                expected_hash="a" * 32,
            )
        # Non-hex characters
        with self.assertRaises(ValidationError):
            ApproveQuarantineItem(
                original_path="C:\\test\\file.png",
                expected_hash="z" * 64,
            )

    # ─────────────────────────────────────────────────────────────────
    # Requirement 9 & 10: File modification detection & Valid quarantine
    # ─────────────────────────────────────────────────────────────────
    def test_file_modification_after_preview_detected(self):
        """If file changes between preview and quarantine, operation is aborted."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            f1 = os.path.join(root, "mod1.txt")
            with open(f1, "w") as f:
                f.write("original content")

            old_hash = hashlib.sha256(b"original content").hexdigest()

            # Tamper with file
            with open(f1, "w") as f:
                f.write("MODIFIED TAMPERED CONTENT")

            req = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(original_path=f1, expected_hash=old_hash)
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.skipped_count, 1)
            self.assertIn("hash mismatch", res.operations[0].message.lower())

    def test_valid_hash_permits_legitimate_quarantine(self):
        """When companion retained copy exists and hash matches, redundant copy is quarantined."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            content = b"VALID_DUPLICATE_PAIR"
            f_hash = hashlib.sha256(content).hexdigest()

            retained = os.path.join(root, "retained.txt")
            redundant = os.path.join(root, "redundant.txt")
            with open(retained, "wb") as f: f.write(content)
            with open(redundant, "wb") as f: f.write(content)

            req = ExecuteRequest(
                folder_path=root,
                approved_quarantines=[
                    ApproveQuarantineItem(
                        original_path=redundant,
                        expected_hash=f_hash,
                        retained_copy_path=retained,
                    )
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            self.assertEqual(res.completed_count, 1)
            self.assertFalse(os.path.isfile(redundant))
            self.assertTrue(os.path.isfile(retained))

    # ─────────────────────────────────────────────────────────────────
    # Requirement 11 & 12: Quarantine folder name validation
    # ─────────────────────────────────────────────────────────────────
    def test_invalid_quarantine_directory_names_rejected(self):
        """Rejects empty, relative, absolute, separators, and reserved names."""
        with tempfile.TemporaryDirectory() as td:
            # Empty
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("", td)
            # Dot / Dot-dot
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name(".", td)
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("..", td)
            # Traversal / Separator
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("../escape", td)
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("sub/dir", td)
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("sub\\dir", td)
            # Reserved Win32 names
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("CON", td)
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("NUL", td)
            with self.assertRaises(ValueError):
                validate_quarantine_folder_name("aux", td)

    def test_category_name_collisions_with_quarantine_directory_rejected(self):
        """Rejects names matching predefined category destination directories."""
        with tempfile.TemporaryDirectory() as td:
            disallowed = ["Images", "images", "Documents", "PDFs", "Code", "Audio", "Video", "Archives", "Other"]
            for name in disallowed:
                with self.assertRaises(ValueError):
                    validate_quarantine_folder_name(name, td)

    # ─────────────────────────────────────────────────────────────────
    # Requirement 13: Category-moved file hash is recorded in SQLite
    # ─────────────────────────────────────────────────────────────────
    def test_category_moved_file_hash_is_recorded(self):
        """Moving a file into a category directory calculates and records its SHA-256 hash."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            content = b"IMAGE_BINARY_DATA_TEST"
            expected_hash = hashlib.sha256(content).hexdigest()

            f = os.path.join(root, "photo.jpg")
            with open(f, "wb") as fp: fp.write(content)

            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=f,
                        category="Images",
                        expected_size_bytes=len(content),
                    )
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            self.assertEqual(res.completed_count, 1)

            records = get_session_records(res.session_id, db_path=db_path)
            self.assertEqual(len(records), 1)
            self.assertIsNotNone(records[0]["sha256_hash"])
            self.assertEqual(records[0]["sha256_hash"].lower(), expected_hash.lower())

    # ─────────────────────────────────────────────────────────────────
    # Requirement 14: Rollback refuses to restore modified files
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_refuses_to_restore_modified_files(self):
        """If a file was modified after organization, rollback detects hash mismatch and aborts."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            f = os.path.join(root, "doc.py")
            with open(f, "w") as fp: fp.write("original doc content")

            # 1. Organize
            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=f,
                        category="Code",
                        expected_size_bytes=len("original doc content"),
                    )
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            dest_file = os.path.join(root, "Code", "doc.py")
            self.assertTrue(os.path.isfile(dest_file))

            # 2. User edits the file while in Documents/ folder
            with open(dest_file, "w") as fp:
                fp.write("EDITED AND TAMPERED CONTENT WHILE IN DOCUMENTS")

            # 3. Attempt rollback
            rb_res = rollback_session(RollbackRequest(session_id=res.session_id), db_path=db_path)
            self.assertEqual(rb_res.restored_count, 0)
            self.assertEqual(rb_res.failed_count, 1)
            self.assertIn("Integrity check failed", rb_res.operations[0].message)
            self.assertIn("hash mismatch", rb_res.operations[0].message)

            # Modified file is preserved at destination and NOT moved back blindly
            with open(dest_file, "r") as fp:
                self.assertEqual(fp.read(), "EDITED AND TAMPERED CONTENT WHILE IN DOCUMENTS")

    # ─────────────────────────────────────────────────────────────────
    # Requirement 15: Rollback preserves existing destination occupants
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_preserves_existing_destination_occupants(self):
        """Rollback will not clobber a new file that has appeared at the original path."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "history.db")
            os.makedirs(root, exist_ok=True)

            f = os.path.join(root, "code.py")
            with open(f, "w") as fp: fp.write("def my_func(): pass")

            # 1. Organize
            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=f,
                        category="Code",
                        expected_size_bytes=len("def my_func(): pass"),
                    )
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            self.assertEqual(res.completed_count, 1)

            # 2. A new file is created at the original location
            with open(f, "w") as fp:
                fp.write("NEW INTRUDER CODE")

            # 3. Rollback
            rb_res = rollback_session(RollbackRequest(session_id=res.session_id), db_path=db_path)
            self.assertEqual(rb_res.restored_count, 0)
            self.assertEqual(rb_res.failed_count, 1)
            self.assertIn("already exists at the original location", rb_res.operations[0].message)

            # Intruder file remains safe and un-clobbered
            with open(f, "r") as fp:
                self.assertEqual(fp.read(), "NEW INTRUDER CODE")


if __name__ == "__main__":
    unittest.main()
