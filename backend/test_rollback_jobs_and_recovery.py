"""
TaskPilot Rollback Jobs & Recovery Test Suite
---------------------------------------------
Tests persistent, resumable background rollback functionality exclusively inside isolated
TemporaryDirectory workspaces and temporary SQLite databases. Never accesses Downloads
or production SQLite storage.
"""

import hashlib
import os
import shutil
import sys
import tempfile
import time
import unittest
from fastapi import HTTPException

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import organizer.execution_jobs as exec_jobs_mod
from organizer.auth import get_auth_token, verify_auth_token
from organizer.duplicates import hash_file_sha256
from organizer.execution import execute_organization_plan
from organizer.execution_jobs import (
    get_execution_job_status,
    list_execution_jobs,
    resume_execution_job,
    start_rollback_job,
)
from organizer.history import (
    create_execution_job_record,
    create_session,
    get_session,
    get_session_records,
    get_session_rolled_back_count,
    get_sessions,
    reconcile_stale_sessions,
    save_operation_record,
)
from organizer.rollback import rollback_session
from organizer.router import start_rollback_execution_job
from organizer.schemas import (
    ApproveMoveItem,
    ApproveQuarantineItem,
    ExecuteRequest,
    RollbackRequest,
)


def _write_file(path: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _wait_for_job(job_id: str, db_path: str, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = get_execution_job_status(job_id, db_path=db_path)
        if snap and snap.status != "RUNNING":
            return snap
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


class TestRollbackJobsAndRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(self.tmp.name)
        self.root = os.path.join(base, "downloads_sim")
        self.db_path = os.path.join(base, "rollback_test.db")
        os.makedirs(self.root, exist_ok=True)

    def tearDown(self):
        with exec_jobs_mod._EXEC_LOCK:
            exec_jobs_mod._EXEC_JOBS.clear()
        self.tmp.cleanup()

    def _seed_mixed_session(self, org_count: int = 4, quar_count: int = 3):
        """Creates an executed session containing both ORGANIZE_MOVE and QUARANTINE_MOVE."""
        orig_paths = []
        moves = []
        quarantines = []

        for i in range(org_count):
            p = _write_file(
                os.path.join(self.root, f"nested_{i // 2}", f"doc_{i}.pdf"),
                f"%PDF-1.4 org payload {i}".encode(),
            )
            orig_paths.append(("ORG", p, f"%PDF-1.4 org payload {i}".encode()))
            moves.append(
                ApproveMoveItem(
                    original_path=p,
                    category="PDFs",
                    expected_size_bytes=os.path.getsize(p),
                )
            )

        retained_content = b"SHARED_DUP_BYTES_999"
        retained_hash = hashlib.sha256(retained_content).hexdigest()
        retained_file = _write_file(os.path.join(self.root, "kept_master.bin"), retained_content)

        for j in range(quar_count):
            qp = _write_file(
                os.path.join(self.root, f"qsub_{j}", "sub2", f"copy_{j}.bin"),
                retained_content,
            )
            orig_paths.append(("QUAR", qp, retained_content))
            quarantines.append(
                ApproveQuarantineItem(
                    original_path=qp,
                    expected_hash=retained_hash,
                    expected_size_bytes=len(retained_content),
                    retained_copy_path=retained_file,
                )
            )

        exec_res = execute_organization_plan(
            ExecuteRequest(
                folder_path=self.root,
                approved_moves=moves,
                approved_quarantines=quarantines,
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
        )
        self.assertEqual(exec_res.status, "COMPLETED")
        self.assertEqual(exec_res.completed_count, org_count + quar_count)
        return exec_res.session_id, orig_paths

    def test_01_background_rollback_job_restores_organize_and_quarantine_moves(self):
        session_id, orig_paths = self._seed_mixed_session(org_count=4, quar_count=3)

        # Remove empty original subdirectories so nested folder recreation is also exercised!
        for _, p, _ in orig_paths:
            self.assertFalse(os.path.exists(p))
            parent = os.path.dirname(p)
            if os.path.normcase(parent) != os.path.normcase(self.root) and os.path.isdir(parent):
                shutil.rmtree(parent, ignore_errors=True)

        job_start = start_rollback_job(RollbackRequest(session_id=session_id), db_path=self.db_path)
        self.assertEqual(job_start.job_type, "ROLLBACK")
        self.assertEqual(job_start.session_id, session_id)

        done = _wait_for_job(job_start.job_id, self.db_path)
        self.assertEqual(done.status, "ROLLED_BACK")
        self.assertEqual(done.completed_count, 7)
        self.assertEqual(done.remaining_count, 0)
        self.assertEqual(done.skipped_count, 0)
        self.assertEqual(done.failed_count, 0)
        self.assertIsNotNone(done.rollback_result)
        self.assertEqual(done.rollback_result.cumulative_rolled_back_count, 7)

        for _, p, data in orig_paths:
            self.assertTrue(os.path.exists(p), f"Missing restored file: {p}")
            with open(p, "rb") as f:
                self.assertEqual(f.read(), data)

        sess = get_session(session_id, db_path=self.db_path)
        self.assertEqual(sess["status"], "ROLLED_BACK")
        self.assertEqual(sess["rolled_back_count"], 7)

    def test_02_interrupted_rollback_resumes_cleanly_with_cumulative_count(self):
        # Build 10 files (6 ORGANIZE_MOVE + 4 QUARANTINE_MOVE)
        session_id, orig_paths = self._seed_mixed_session(org_count=6, quar_count=4)

        # Manually restore 4 records cleanly AND mark them rolled_back=1 to simulate
        # a previous rollback run that completed 4 items before backend crash/restart.
        records = get_session_records(session_id, db_path=self.db_path)
        self.assertEqual(len(records), 10)

        from organizer.history import mark_record_rolled_back
        for rec in reversed(records[-4:]):
            os.makedirs(os.path.dirname(rec["original_path"]), exist_ok=True)
            os.replace(rec["destination_path"], rec["original_path"])
            mark_record_rolled_back(rec["id"], db_path=self.db_path)

        # Simulate stale orphaned RUNNING rollback job row left by a crashed process
        job_id = "rb-crashed-01"
        create_execution_job_record(
            {
                "job_id": job_id,
                "job_type": "ROLLBACK",
                "request_fingerprint": "fp-rb-crashed-01",
                "session_id": session_id,
                "root_path": self.root,
                "status": "RUNNING",
                "phase": "rolling_back",
                "phase_label": "Restoring files...",
                "total_requested": 10,
                "completed_count": 4,
                "skipped_count": 0,
                "failed_count": 0,
                "payload_json": RollbackRequest(session_id=session_id).model_dump_json(),
            },
            db_path=self.db_path,
        )

        # Clear memory -> get_execution_job_status reconciles crashed job as INTERRUPTED
        with exec_jobs_mod._EXEC_LOCK:
            exec_jobs_mod._EXEC_JOBS.clear()

        interrupted = get_execution_job_status(job_id, db_path=self.db_path)
        self.assertEqual(interrupted.status, "INTERRUPTED")
        self.assertTrue(interrupted.can_resume)
        self.assertEqual(interrupted.completed_count, 4)
        self.assertEqual(interrupted.remaining_count, 6)

        # Resume rollback job
        resumed = resume_execution_job(job_id, db_path=self.db_path)
        self.assertEqual(resumed.job_id, job_id)
        done = _wait_for_job(job_id, self.db_path)

        self.assertEqual(done.status, "ROLLED_BACK")
        self.assertEqual(done.completed_count, 10)
        self.assertEqual(done.remaining_count, 0)
        self.assertEqual(done.rollback_result.restored_count, 6, "Should restore only remaining 6")
        self.assertEqual(done.rollback_result.cumulative_rolled_back_count, 10, "Cumulative total must be 10")

        sess = get_session(session_id, db_path=self.db_path)
        self.assertEqual(sess["status"], "ROLLED_BACK")
        self.assertEqual(sess["rolled_back_count"], 10)
        self.assertEqual(get_session_rolled_back_count(session_id, db_path=self.db_path), 10)

        for _, p, data in orig_paths:
            self.assertTrue(os.path.exists(p))
            with open(p, "rb") as f:
                self.assertEqual(f.read(), data)

    def test_03_cumulative_rolled_back_count_across_partial_sync_runs(self):
        session_id, orig_paths = self._seed_mixed_session(org_count=3, quar_count=1)
        conflict_path = orig_paths[0][1]
        _write_file(conflict_path, b"OCCUPANT_1")

        # Run 1: restores 3, 1 conflict blocks
        r1 = rollback_session(
            RollbackRequest(session_id=session_id),
            db_path=self.db_path,
            classify_conflicts_as_skipped=True,
        )
        self.assertEqual(r1.status, "PARTIALLY_ROLLED_BACK")
        self.assertEqual(r1.restored_count, 3)
        self.assertEqual(r1.skipped_count, 1)
        self.assertEqual(r1.cumulative_rolled_back_count, 3)

        # Resolve conflict and Run 2 -> cumulative must equal 4 (not overwritten with 1!)
        os.remove(conflict_path)
        r2 = rollback_session(
            RollbackRequest(session_id=session_id),
            db_path=self.db_path,
            classify_conflicts_as_skipped=True,
        )
        self.assertEqual(r2.status, "ROLLED_BACK")
        self.assertEqual(r2.restored_count, 1)
        self.assertEqual(r2.cumulative_rolled_back_count, 4)

        sess = get_session(session_id, db_path=self.db_path)
        self.assertEqual(sess["status"], "ROLLED_BACK")
        self.assertEqual(sess["rolled_back_count"], 4)

    def test_04_destination_conflicts_skipped_never_overwritten_and_hash_mismatch_fails(self):
        session_id, orig_paths = self._seed_mixed_session(org_count=2, quar_count=2)

        # Create occupant at 1 ORGANIZE_MOVE origin & 1 QUARANTINE_MOVE origin
        org_conflict_path = orig_paths[0][1]
        quar_conflict_path = orig_paths[2][1]
        _write_file(org_conflict_path, b"DO_NOT_OVERWRITE_ORG")
        _write_file(quar_conflict_path, b"DO_NOT_OVERWRITE_QUAR")

        # Corrupt 1 remaining file inside PDFs destination so SHA-256 mismatch triggers FAILED
        records = get_session_records(session_id, db_path=self.db_path)
        corrupt_rec = next(r for r in records if r["original_path"] == orig_paths[1][1])
        _write_file(corrupt_rec["destination_path"], b"CORRUPTED_MODIFIED_CONTENT")

        job = start_rollback_job(RollbackRequest(session_id=session_id), db_path=self.db_path)
        done = _wait_for_job(job.job_id, self.db_path)

        # Only orig_paths[3] (1 file) should restore cleanly; 2 conflicts skipped; 1 hash mismatch failed!
        self.assertEqual(done.status, "PARTIALLY_ROLLED_BACK")
        self.assertEqual(done.completed_count, 1)
        self.assertEqual(done.skipped_count, 2)
        self.assertEqual(done.failed_count, 1)
        self.assertEqual(done.remaining_count, 3)

        # Verify occupants NEVER overwritten
        with open(org_conflict_path, "rb") as f:
            self.assertEqual(f.read(), b"DO_NOT_OVERWRITE_ORG")
        with open(quar_conflict_path, "rb") as f:
            self.assertEqual(f.read(), b"DO_NOT_OVERWRITE_QUAR")

        # Verify corrupted file was NOT restored over original path
        self.assertFalse(os.path.exists(orig_paths[1][1]))
        # Clean file restored cleanly
        self.assertTrue(os.path.exists(orig_paths[3][1]))

    def test_05_failed_job_resume_preserves_progress_and_completes(self):
        session_id, orig_paths = self._seed_mixed_session(org_count=4, quar_count=0)
        records = get_session_records(session_id, db_path=self.db_path)

        from organizer.history import mark_record_rolled_back
        for rec in records[:2]:
            os.makedirs(os.path.dirname(rec["original_path"]), exist_ok=True)
            os.replace(rec["destination_path"], rec["original_path"])
            mark_record_rolled_back(rec["id"], db_path=self.db_path)

        job_id = "rb-failed-01"
        create_execution_job_record(
            {
                "job_id": job_id,
                "job_type": "ROLLBACK",
                "request_fingerprint": "fp-rb-failed-01",
                "session_id": session_id,
                "root_path": self.root,
                "status": "FAILED",
                "phase": "failed",
                "phase_label": "Simulated crash failure.",
                "total_requested": 4,
                "completed_count": 2,
                "skipped_count": 0,
                "failed_count": 0,
                "payload_json": RollbackRequest(session_id=session_id).model_dump_json(),
                "error_message": "Simulated transient I/O failure",
            },
            db_path=self.db_path,
        )

        snap = get_execution_job_status(job_id, db_path=self.db_path)
        self.assertTrue(snap.can_resume)
        self.assertEqual(snap.completed_count, 2)
        self.assertEqual(snap.remaining_count, 2)

        resumed = resume_execution_job(job_id, db_path=self.db_path)
        done = _wait_for_job(resumed.job_id, self.db_path)
        self.assertEqual(done.status, "ROLLED_BACK")
        self.assertEqual(done.completed_count, 4)
        self.assertEqual(get_session(session_id, db_path=self.db_path)["rolled_back_count"], 4)

    def test_06_parent_caching_containment_and_auth_guard(self):
        # Create a session record pointing outside root -> must be blocked safely even with caching!
        outside_path = os.path.join(os.path.dirname(self.root), "outside_secret.txt")
        _write_file(outside_path, b"SECRET")
        inside_file = _write_file(os.path.join(self.root, "PDFs", "ok.pdf"), b"PDF_DATA")

        sid = "session-containment-test"
        create_session(sid, self.root, total_requested=2, status="COMPLETED", db_path=self.db_path)
        save_operation_record(
            {
                "session_id": sid,
                "timestamp": "2026-12-03T00:00:00+00:00",
                "original_path": outside_path,
                "destination_path": inside_file,
                "operation_type": "ORGANIZE_MOVE",
                "file_size_bytes": 8,
                "sha256_hash": hash_file_sha256(inside_file),
                "status": "COMPLETED",
                "rolled_back": 0,
            },
            db_path=self.db_path,
        )

        rb = rollback_session(RollbackRequest(session_id=sid), db_path=self.db_path)
        self.assertEqual(rb.restored_count, 0)
        self.assertEqual(rb.failed_count, 1)
        self.assertIn("outside the session root", rb.operations[0].message)

        # Auth token guard on router endpoint
        with self.assertRaises(HTTPException) as ctx:
            verify_auth_token("wrong-token")
        self.assertEqual(ctx.exception.status_code, 401)
        tok = get_auth_token()
        self.assertEqual(verify_auth_token(tok), tok)


if __name__ == "__main__":
    unittest.main(verbosity=2)
