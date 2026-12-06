"""
TaskPilot Phase 3 - Critical Safety Remediation Test Suite (Batch 1)
-------------------------------------------------------------------
Validates:
1. Strict CORS configuration: No wildcard origins.
2. Prevention of silent destination overwrites in execution and rollback.
3. Simulated race condition collision during file movement.
4. Upfront session persistence with IN_PROGRESS status.
5. Incremental transaction recording after each successful move.
6. Partial failure handling: previously completed operations remain logged.
7. Session status transitions (COMPLETED, PARTIALLY_COMPLETED, FAILED).
8. Logging failure recovery (safe rollback on unloggable move).
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from main import app
from organizer.history import (
    get_session,
    get_session_records,
)
from organizer.utils import (
    safe_move_no_overwrite,
    DestinationCollisionError,
)
from organizer.execution import execute_organization_plan
from organizer.rollback import rollback_session
from organizer.schemas import (
    ExecuteRequest,
    ApproveMoveItem,
    RollbackRequest,
)


class TestCriticalRemediationBatch1(unittest.TestCase):
    """
    Test suite for the three critical safety remediations:
    - FIX 1: CORS restriction
    - FIX 2: Non-overwriting file moves
    - FIX 3: Durable incremental transaction persistence
    """

    # ─────────────────────────────────────────────────────────────────
    # FIX 1 Tests: CORS Restrictions
    # ─────────────────────────────────────────────────────────────────

    def test_cors_no_wildcards(self):
        """Verify CORS allowed origins do not contain '*' and only allow local dev origins."""
        cors_middlewares = [
            m for m in app.user_middleware
            if "CORSMiddleware" in str(m.cls)
        ]
        self.assertTrue(len(cors_middlewares) > 0, "CORSMiddleware should be installed on FastAPI app.")
        cors_kwargs = cors_middlewares[0].kwargs
        allow_origins = cors_kwargs.get("allow_origins", [])

        self.assertNotIn("*", allow_origins, "CORS allow_origins must NEVER contain wildcard '*'.")
        self.assertIn("http://localhost:5173", allow_origins, "http://localhost:5173 must be allowed.")
        self.assertIn("http://127.0.0.1:5173", allow_origins, "http://127.0.0.1:5173 must be allowed.")

        # Ensure no arbitrary external origins are permitted
        self.assertNotIn("http://evil.com", allow_origins)
        self.assertNotIn("https://attacker.site", allow_origins)

    # ─────────────────────────────────────────────────────────────────
    # FIX 2 Tests: Prevent Destination Overwrite (Execution & Rollback)
    # ─────────────────────────────────────────────────────────────────

    def test_safe_move_no_overwrite_direct(self):
        """safe_move_no_overwrite must refuse to overwrite existing files and preserve content."""
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "source.txt")
            dst = os.path.join(td, "dest.txt")

            with open(src, "w") as f:
                f.write("source data")
            with open(dst, "w") as f:
                f.write("existing destination data")

            with self.assertRaises(DestinationCollisionError):
                safe_move_no_overwrite(src, dst)

            # Destination must remain completely unaltered
            with open(dst, "r") as f:
                self.assertEqual(f.read(), "existing destination data")
            # Source must remain untouched
            self.assertTrue(os.path.isfile(src))

    def test_execution_refuses_to_overwrite_existing_destination(self):
        """Category organization must skip moves that collide with an existing destination file."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            src_file = os.path.join(root, "photo.png")
            with open(src_file, "w") as f:
                f.write("new image file")

            # Pre-create the destination file in the Images/ folder
            dest_dir = os.path.join(root, "Images")
            os.makedirs(dest_dir, exist_ok=True)
            dest_file = os.path.join(dest_dir, "photo.png")
            with open(dest_file, "w") as f:
                f.write("PRE-EXISTING IMPORTANT IMAGE")

            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=src_file,
                        category="Images",
                        expected_size_bytes=len("new image file"),
                    )
                ],
                approved_quarantines=[],
            )

            res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.skipped_count, 1)
            self.assertEqual(res.operations[0].status, "SKIPPED")
            self.assertIn("Destination conflict", res.operations[0].message)

            # Crucial assertion: The pre-existing file was NEVER overwritten
            with open(dest_file, "r") as f:
                self.assertEqual(f.read(), "PRE-EXISTING IMPORTANT IMAGE")
            # Source file is still at original location
            self.assertTrue(os.path.isfile(src_file))

    def test_simulated_race_condition_collision_during_move(self):
        """Simulate a race condition where a destination file appears during the move operation."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            src_file = os.path.join(root, "notes.txt")
            with open(src_file, "w") as f:
                f.write("my notes")

            dest_dir = os.path.join(root, "Documents")
            dest_file = os.path.join(dest_dir, "notes.txt")

            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=src_file,
                        category="Documents",
                        expected_size_bytes=len("my notes"),
                    )
                ],
            )

            # Patch safe_move_no_overwrite to simulate raising DestinationCollisionError
            # as would happen if a background thread created dest_file at the exact moment
            with patch("organizer.execution.safe_move_no_overwrite", side_effect=DestinationCollisionError("Atomic race collision")):
                res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.skipped_count, 1)
            self.assertEqual(res.operations[0].status, "SKIPPED")
            self.assertIn("Destination conflict", res.operations[0].message)

    def test_rollback_refuses_to_overwrite_existing_file(self):
        """Rollback must refuse to restore if a file now exists at the original path."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            src_file = os.path.join(root, "sheet.xlsx")
            with open(src_file, "w") as f:
                f.write("spreadsheet 1")

            # 1. Execute initial move
            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(
                        original_path=src_file,
                        category="Spreadsheets",
                        expected_size_bytes=len("spreadsheet 1"),
                    )
                ],
            )
            res = execute_organization_plan(req, db_path=db_path)
            self.assertEqual(res.completed_count, 1)

            # 2. User creates a NEW file at the original location before rollback
            with open(src_file, "w") as f:
                f.write("NEW OCCUPANT FILE AT ORIGINAL LOCATION")

            # 3. Attempt rollback
            rb_res = rollback_session(RollbackRequest(session_id=res.session_id), db_path=db_path)

            self.assertEqual(rb_res.restored_count, 0)
            self.assertEqual(rb_res.failed_count, 1)
            self.assertIn("already exists", rb_res.operations[0].message)

            # Crucial assertion: New occupant at original location is preserved
            with open(src_file, "r") as f:
                self.assertEqual(f.read(), "NEW OCCUPANT FILE AT ORIGINAL LOCATION")

    # ─────────────────────────────────────────────────────────────────
    # FIX 3 Tests: Durable Incremental Transaction Persistence
    # ─────────────────────────────────────────────────────────────────

    def test_session_created_upfront_with_in_progress_status(self):
        """A session record must be committed with IN_PROGRESS status before moves start."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            src_file = os.path.join(root, "data.csv")
            with open(src_file, "w") as f:
                f.write("a,b,c")

            observed_status = []

            # Spy on save_operation_record to check session status in DB during execution
            from organizer import execution
            orig_save_op = execution.save_operation_record

            def spy_save_op(record, db_path=None):
                sess = get_session(record["session_id"], db_path=db_path)
                if sess:
                    observed_status.append(sess["status"])
                return orig_save_op(record, db_path=db_path)

            with patch.object(execution, "save_operation_record", side_effect=spy_save_op):
                req = ExecuteRequest(
                    folder_path=root,
                    approved_moves=[
                        ApproveMoveItem(
                            original_path=src_file,
                            category="Spreadsheets",
                            expected_size_bytes=len("a,b,c"),
                        )
                    ],
                )
                res = execute_organization_plan(req, db_path=db_path)

            # During execution of the operation, the session was already IN_PROGRESS in SQLite
            self.assertIn("IN_PROGRESS", observed_status)
            # Upon normal completion, session status updated to COMPLETED
            final_sess = get_session(res.session_id, db_path=db_path)
            self.assertEqual(final_sess["status"], "COMPLETED")

    def test_incremental_persistence_after_each_successful_move(self):
        """Operation records must be incrementally committed after each successful move."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            moves = []
            for i in range(3):
                p = os.path.join(root, f"file_{i}.txt")
                with open(p, "w") as f:
                    f.write(f"content {i}")
                moves.append(
                    ApproveMoveItem(
                        original_path=p,
                        category="Documents",
                        expected_size_bytes=len(f"content {i}"),
                    )
                )

            recorded_counts = []
            from organizer import execution
            orig_save_op = execution.save_operation_record

            def count_spy(record, db_path=None):
                result = orig_save_op(record, db_path=db_path)
                recs = get_session_records(record["session_id"], db_path=db_path)
                recorded_counts.append(len(recs))
                return result

            with patch.object(execution, "save_operation_record", side_effect=count_spy):
                req = ExecuteRequest(folder_path=root, approved_moves=moves)
                res = execute_organization_plan(req, db_path=db_path)

            # Verified incremental commits: 1 record, then 2 records, then 3 records
            self.assertEqual(recorded_counts, [1, 2, 3])
            self.assertEqual(res.completed_count, 3)

    def test_partial_failure_preserves_previously_completed_records(self):
        """If execution fails or crashes halfway, previously completed moves remain persisted in SQLite."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            f1 = os.path.join(root, "good1.txt")
            f2 = os.path.join(root, "good2.txt")
            f3 = os.path.join(root, "bad3.txt")

            with open(f1, "w") as f: f.write("111")
            with open(f2, "w") as f: f.write("222")
            with open(f3, "w") as f: f.write("333")

            moves = [
                ApproveMoveItem(original_path=f1, category="Documents", expected_size_bytes=3),
                ApproveMoveItem(original_path=f2, category="Documents", expected_size_bytes=3),
                ApproveMoveItem(original_path=f3, category="Documents", expected_size_bytes=3),
            ]

            from organizer import execution
            orig_safe_move = execution.safe_move_no_overwrite

            # Simulate failure specifically on the 3rd file
            def fail_on_third(src, dst):
                if "bad3" in src:
                    raise PermissionError("[WinError 5] Access denied simulating crash/lock")
                return orig_safe_move(src, dst)

            with patch.object(execution, "safe_move_no_overwrite", side_effect=fail_on_third):
                req = ExecuteRequest(folder_path=root, approved_moves=moves)
                res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(res.completed_count, 2)
            self.assertEqual(res.failed_count, 1)
            self.assertEqual(res.status, "PARTIALLY_COMPLETED")

            # Crucial verification: Check SQLite database directly
            records = get_session_records(res.session_id, db_path=db_path)
            self.assertEqual(len(records), 3)
            self.assertEqual(records[0]["status"], "COMPLETED")
            self.assertEqual(records[1]["status"], "COMPLETED")
            self.assertEqual(records[2]["status"], "FAILED")

            sess = get_session(res.session_id, db_path=db_path)
            self.assertEqual(sess["status"], "PARTIALLY_COMPLETED")
            self.assertEqual(sess["completed_count"], 2)
            self.assertEqual(sess["failed_count"], 1)

            # The 2 successfully moved files are fully eligible for rollback!
            rb_res = rollback_session(RollbackRequest(session_id=res.session_id), db_path=db_path)
            self.assertEqual(rb_res.restored_count, 2)
            self.assertTrue(os.path.isfile(f1))
            self.assertTrue(os.path.isfile(f2))

    def test_logging_failure_triggers_safe_recovery(self):
        """If database logging fails after move, engine must safely restore file and report failure."""
        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "scan_root")
            db_path = os.path.join(td, "test_history.db")
            os.makedirs(root, exist_ok=True)

            f1 = os.path.join(root, "unloggable.txt")
            with open(f1, "w") as f:
                f.write("critical data")

            req = ExecuteRequest(
                folder_path=root,
                approved_moves=[
                    ApproveMoveItem(original_path=f1, category="Documents", expected_size_bytes=len("critical data"))
                ],
            )

            from organizer import execution
            # Force save_operation_record to fail with database disk error
            with patch.object(execution, "save_operation_record", side_effect=IOError("Database disk full")):
                res = execute_organization_plan(req, db_path=db_path)

            self.assertEqual(res.completed_count, 0)
            self.assertEqual(res.failed_count, 1)
            self.assertIn("Transaction logging failed", res.operations[0].message)
            self.assertIn("Safe recovery succeeded", res.operations[0].message)

            # Crucial verification: File was safely restored to original path!
            self.assertTrue(os.path.isfile(f1))
            with open(f1, "r") as f:
                self.assertEqual(f.read(), "critical data")


if __name__ == "__main__":
    unittest.main()
