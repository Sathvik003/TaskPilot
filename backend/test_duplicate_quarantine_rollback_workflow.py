"""
TaskPilot File Organizer - Duplicate Quarantine and Rollback Workflow Verification
-----------------------------------------------------------------------------------
Verifies the complete lifecycle of duplicate quarantine and rollback:
1. Duplicate detection correctly identifies files using SHA-256 hashes, not filenames.
2. Recommended retained copy is protected by backend enforcement, not just frontend.
3. Only explicitly approved redundant copies can be quarantined.
4. Quarantined files are moved into .TaskPilot_Quarantine and never permanently deleted.
5. Original path, destination path, SHA-256 hash, and status are recorded in SQLite.
6. Rollback successfully restores quarantined files to their exact original locations.
7. Rollback refuses to overwrite existing files and validates paths and content hashes.
8. Failed or skipped quarantine operations are accurately reflected in session history.
"""

import os
import sys
import tempfile
import hashlib
import unittest
from pathlib import Path

# Ensure backend root is on sys.path
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from organizer.scanner import scan_folder
from organizer.duplicates import hash_file_sha256
from organizer.execution import execute_organization_plan
from organizer.rollback import rollback_session
from organizer.schemas import (
    ExecuteRequest,
    ApproveQuarantineItem,
    RollbackRequest,
)
from organizer.history import (
    init_db,
    get_session,
    get_session_records,
)


class TestDuplicateQuarantineRollbackWorkflow(unittest.TestCase):
    """
    Focused verification tests for duplicate quarantine and rollback workflows.
    Uses temporary directories and isolated SQLite databases exclusively.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root_path = str(Path(self.temp_dir.name).resolve())
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        init_db(self.db_path)

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass
        if os.path.exists(self.db_path):
            try:
                os.remove(self.db_path)
            except OSError:
                pass

    # ─────────────────────────────────────────────────────────────────
    # Verification 1: SHA-256 content hashes, not filenames
    # ─────────────────────────────────────────────────────────────────
    def test_duplicate_detection_by_content_hash_not_filename(self):
        """
        Files with different filenames and extensions but identical content
        must be grouped as duplicates. Files with same name but different content
        must NOT be grouped.
        """
        shared_content = b"Content-Based-SHA256-Duplicate-Verification-12345"
        shared_hash = hashlib.sha256(shared_content).hexdigest()

        # 1. Identical content, completely different filenames and extensions
        f1 = os.path.join(self.root_path, "document.txt")
        f2 = os.path.join(self.root_path, "backup_copy.log")
        f3 = os.path.join(self.root_path, "archive_data.bin")
        for p in [f1, f2, f3]:
            with open(p, "wb") as f:
                f.write(shared_content)

        # 2. Same filename as f1 in subfolder, but completely different content
        sub = os.path.join(self.root_path, "sub")
        os.makedirs(sub, exist_ok=True)
        f_diff = os.path.join(sub, "document.txt")
        with open(f_diff, "wb") as f:
            f.write(b"completely different content in subfolder")

        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=False)
        self.assertIsNotNone(scan_res.duplicates)

        dups = scan_res.duplicates
        # Only 1 group should exist: the group with shared_hash
        self.assertEqual(len(dups.groups), 1)
        group = dups.groups[0]
        self.assertEqual(group.file_hash, shared_hash)
        self.assertEqual(group.copy_count, 3)

        group_paths = [os.path.normpath(f.path) for f in group.files]
        self.assertIn(os.path.normpath(f1), group_paths)
        self.assertIn(os.path.normpath(f2), group_paths)
        self.assertIn(os.path.normpath(f3), group_paths)
        # f_diff must NOT be in the group despite having name "document.txt"
        self.assertNotIn(os.path.normpath(f_diff), group_paths)

    # ─────────────────────────────────────────────────────────────────
    # Verification 2: Backend enforcement of duplicate retention invariant
    # ─────────────────────────────────────────────────────────────────
    def test_backend_duplicate_retention_invariant_enforcement(self):
        """
        The backend independently refuses to quarantine all copies of a duplicate group
        even if client payload requests all of them.
        """
        content = b"CRITICAL_DATA_RETENTION_PROTECTION"
        f_hash = hashlib.sha256(content).hexdigest()

        f1 = os.path.join(self.root_path, "copy1.txt")
        f2 = os.path.join(self.root_path, "copy2.txt")
        with open(f1, "wb") as f: f.write(content)
        with open(f2, "wb") as f: f.write(content)

        # Attempt to quarantine both copies without confirmation override
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=f1,
                    expected_hash=f_hash,
                    is_retained_copy=False,
                    override_retained=True,
                ),
                ApproveQuarantineItem(
                    original_path=f2,
                    expected_hash=f_hash,
                    is_retained_copy=False,
                    override_retained=True,
                ),
            ],
            quarantine_folder_name=".TaskPilot_Quarantine",
            quarantine_all_override_confirmation=None,
        )

        resp = execute_organization_plan(req, db_path=self.db_path)
        # Both must be SKIPPED by backend retention enforcement
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 2)
        for op in resp.operations:
            self.assertEqual(op.status, "SKIPPED")
            self.assertIn("Duplicate retention invariant", op.message)

        # Both files must still safely exist on disk
        self.assertTrue(os.path.isfile(f1))
        self.assertTrue(os.path.isfile(f2))

    # ─────────────────────────────────────────────────────────────────
    # Verification 3: Only explicitly approved redundant copies quarantined
    # ─────────────────────────────────────────────────────────────────
    def test_only_approved_redundant_copies_quarantined(self):
        """
        When 1 copy is approved for quarantine out of 3 copies, only that approved
        copy is moved. The other 2 copies remain untouched in their original locations.
        """
        content = b"THREE_COPIES_CONTENT_SAMPLE"
        f_hash = hashlib.sha256(content).hexdigest()

        f1 = os.path.join(self.root_path, "retained_master.txt")
        f2 = os.path.join(self.root_path, "unapproved_copy.txt")
        f3 = os.path.join(self.root_path, "approved_redundant_copy.txt")
        for p in [f1, f2, f3]:
            with open(p, "wb") as f: f.write(content)

        # Only approve f3 for quarantine
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=f3,
                    expected_hash=f_hash,
                    retained_copy_path=f1,
                ),
            ],
        )

        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 1)
        self.assertEqual(resp.skipped_count, 0)
        self.assertEqual(resp.failed_count, 0)

        # f1 and f2 must remain in place untouched
        self.assertTrue(os.path.isfile(f1))
        self.assertTrue(os.path.isfile(f2))
        # f3 was moved into quarantine
        self.assertFalse(os.path.isfile(f3))
        quar_dir = os.path.join(self.root_path, ".TaskPilot_Quarantine")
        self.assertTrue(os.path.isfile(os.path.join(quar_dir, "approved_redundant_copy.txt")))

    # ─────────────────────────────────────────────────────────────────
    # Verification 4: Files moved to quarantine, never permanently deleted
    # ─────────────────────────────────────────────────────────────────
    def test_quarantined_files_moved_never_deleted_with_unique_naming(self):
        """
        Multiple files with identical basenames from different subfolders
        are quarantined into .TaskPilot_Quarantine with safe unique naming.
        No files are deleted or overwritten.
        """
        content = b"IDENTICAL_CONTENT_DIFFERENT_FOLDERS"
        f_hash = hashlib.sha256(content).hexdigest()

        # Create master retained in root
        master = os.path.join(self.root_path, "data.txt")
        with open(master, "wb") as f: f.write(content)

        # Create sub1/data.txt and sub2/data.txt
        sub1 = os.path.join(self.root_path, "sub1")
        sub2 = os.path.join(self.root_path, "sub2")
        os.makedirs(sub1, exist_ok=True)
        os.makedirs(sub2, exist_ok=True)

        copy1 = os.path.join(sub1, "data.txt")
        copy2 = os.path.join(sub2, "data.txt")
        with open(copy1, "wb") as f: f.write(content)
        with open(copy2, "wb") as f: f.write(content)

        # Quarantine both copy1 and copy2
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(original_path=copy1, expected_hash=f_hash, retained_copy_path=master),
                ApproveQuarantineItem(original_path=copy2, expected_hash=f_hash, retained_copy_path=master),
            ],
        )

        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 2)

        quar_dir = os.path.join(self.root_path, ".TaskPilot_Quarantine")
        self.assertTrue(os.path.isdir(quar_dir))

        # Check quarantine directory contents: must have 2 distinct files
        quar_files = os.listdir(quar_dir)
        self.assertEqual(len(quar_files), 2)
        # Both must preserve the original content
        for qf in quar_files:
            full_qp = os.path.join(quar_dir, qf)
            self.assertEqual(hash_file_sha256(full_qp), f_hash)

    # ─────────────────────────────────────────────────────────────────
    # Verification 5: Accurate SQLite transaction logging
    # ─────────────────────────────────────────────────────────────────
    def test_accurate_transaction_history_recording(self):
        """
        Verify that original_path, destination_path, sha256_hash, operation_type,
        and status are properly recorded in operation_records.
        """
        content = b"TRANSACTION_AUDIT_LOG_VERIFICATION"
        f_hash = hashlib.sha256(content).hexdigest()

        master = os.path.join(self.root_path, "master.log")
        dup = os.path.join(self.root_path, "redundant.log")
        with open(master, "wb") as f: f.write(content)
        with open(dup, "wb") as f: f.write(content)

        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=dup,
                    expected_hash=f_hash,
                    retained_copy_path=master,
                )
            ],
        )

        resp = execute_organization_plan(req, db_path=self.db_path)
        session_id = resp.session_id

        # Query session and records directly from SQLite
        session = get_session(session_id, db_path=self.db_path)
        self.assertIsNotNone(session)
        self.assertEqual(session["status"], "COMPLETED")
        self.assertEqual(session["completed_count"], 1)
        self.assertEqual(session["total_requested"], 1)

        records = get_session_records(session_id, db_path=self.db_path)
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(os.path.normpath(rec["original_path"]), os.path.normpath(dup))
        self.assertIn(".TaskPilot_Quarantine", rec["destination_path"])
        self.assertEqual(rec["sha256_hash"], f_hash)
        self.assertEqual(rec["operation_type"], "QUARANTINE_MOVE")
        self.assertEqual(rec["status"], "COMPLETED")
        self.assertEqual(rec["file_size_bytes"], len(content))
        self.assertEqual(rec["rolled_back"], 0)

    # ─────────────────────────────────────────────────────────────────
    # Verification 6: Rollback restores quarantined files to original paths
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_restores_quarantined_files(self):
        """
        Rollback moves quarantined files back to their exact original locations
        and updates the database transaction records.
        """
        content = b"RESTORE_ME_BACK_TO_MY_FOLDER"
        f_hash = hashlib.sha256(content).hexdigest()

        master = os.path.join(self.root_path, "keeper.bin")
        with open(master, "wb") as f: f.write(content)

        sub = os.path.join(self.root_path, "original_subfolder")
        os.makedirs(sub, exist_ok=True)
        orig_file = os.path.join(sub, "nested_file.bin")
        with open(orig_file, "wb") as f: f.write(content)

        # 1. Execute quarantine
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=orig_file,
                    expected_hash=f_hash,
                    retained_copy_path=master,
                )
            ],
        )
        exec_resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(exec_resp.completed_count, 1)
        session_id = exec_resp.session_id

        # Verify moved to quarantine
        self.assertFalse(os.path.isfile(orig_file))

        # 2. Execute rollback
        roll_req = RollbackRequest(session_id=session_id)
        roll_resp = rollback_session(roll_req, db_path=self.db_path)

        self.assertEqual(roll_resp.status, "ROLLED_BACK")
        self.assertEqual(roll_resp.restored_count, 1)
        self.assertEqual(roll_resp.failed_count, 0)
        self.assertEqual(roll_resp.operations[0].status, "RESTORED")

        # 3. Verify file is back in original folder with verified content
        self.assertTrue(os.path.isfile(orig_file))
        with open(orig_file, "rb") as f:
            self.assertEqual(f.read(), content)

        # 4. Verify database record marked rolled_back
        records = get_session_records(session_id, db_path=self.db_path)
        self.assertEqual(records[0]["rolled_back"], 1)

    # ─────────────────────────────────────────────────────────────────
    # Verification 7: Rollback refuses overwrites, validates hashes & paths
    # ─────────────────────────────────────────────────────────────────
    def test_rollback_refuses_overwrite_and_validates_integrity(self):
        """
        Rollback refuses to overwrite a newly created file at original_path.
        Rollback refuses to restore a file modified inside quarantine.
        """
        content = b"VALIDATE_INTEGRITY_AND_NO_OVERWRITE"
        f_hash = hashlib.sha256(content).hexdigest()

        master = os.path.join(self.root_path, "master.txt")
        target1 = os.path.join(self.root_path, "target1.txt")
        target2 = os.path.join(self.root_path, "target2.txt")
        for p in [master, target1, target2]:
            with open(p, "wb") as f: f.write(content)

        # Quarantine both target1 and target2
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(original_path=target1, expected_hash=f_hash, retained_copy_path=master),
                ApproveQuarantineItem(original_path=target2, expected_hash=f_hash, retained_copy_path=master),
            ],
        )
        exec_resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(exec_resp.completed_count, 2)
        session_id = exec_resp.session_id

        records = get_session_records(session_id, db_path=self.db_path)

        # Case A: Occupy target1's original path with a new file -> Rollback must NOT overwrite
        with open(target1, "wb") as f:
            f.write(b"newly created occupant at target1")

        # Case B: Modify target2 inside quarantine -> Rollback must detect hash corruption
        q_path2 = records[1]["destination_path"]
        with open(q_path2, "wb") as f:
            f.write(b"corrupted or modified while in quarantine")

        # Execute rollback
        roll_resp = rollback_session(RollbackRequest(session_id=session_id), db_path=self.db_path)
        self.assertEqual(roll_resp.restored_count, 0)
        self.assertEqual(roll_resp.failed_count, 2)

        # Verify occupant at target1 was preserved (never overwritten)
        with open(target1, "rb") as f:
            self.assertEqual(f.read(), b"newly created occupant at target1")

    # ─────────────────────────────────────────────────────────────────
    # Verification 8: Skipped and failed quarantine reflected in history
    # ─────────────────────────────────────────────────────────────────
    def test_skipped_and_failed_quarantines_in_session_history(self):
        """
        Skipped (due to missing file, hash mismatch, etc.) or failed quarantine
        operations must be recorded in SQLite operation_records and session summary.
        """
        content = b"REPRESENTED_IN_HISTORY_TEST"
        f_hash = hashlib.sha256(content).hexdigest()

        f1 = os.path.join(self.root_path, "exists.txt")
        with open(f1, "wb") as f: f.write(content)

        # Path that does not exist on disk
        missing_path = os.path.join(self.root_path, "does_not_exist.txt")

        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=missing_path,
                    expected_hash=f_hash,
                )
            ],
        )

        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 1)
        self.assertEqual(resp.status, "SKIPPED")

        session = get_session(resp.session_id, db_path=self.db_path)
        self.assertEqual(session["status"], "SKIPPED")
        self.assertEqual(session["skipped_count"], 1)
        self.assertEqual(session["completed_count"], 0)

        records = get_session_records(resp.session_id, db_path=self.db_path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "SKIPPED")
        self.assertIn("no longer exists", records[0]["error_message"])


if __name__ == "__main__":
    unittest.main()
