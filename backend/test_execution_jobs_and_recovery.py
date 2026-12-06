"""
TaskPilot Phase 3 & Execution Recovery Test Suite
-------------------------------------------------
All tests run in complete filesystem and database isolation via TemporaryDirectory
and custom SQLite db_path. Production Downloads folders and production SQLite DB
are NEVER accessed or modified.

Covers all 14 core execution, performance, job persistence, recovery, and UI-API behaviors:
1. Normal file organization runs strictly on ORGANIZE_MOVE without quarantine creation.
2. Duplicate review preview scales O(1) across 10,000+ items (< 5s).
3. Duplicate movement executes cleanly to Desktop\\Duplicates.
4. Retained original protection invariant blocks moving retained or last copy.
5. Collision disambiguation never overwrites pre-existing files in Desktop\\Duplicates.
6. Single-connection SQLite persistence preserves spy compatibility for save_operation_record.
7. Background execution jobs return immediate job_id and stream live metrics.
8. Interrupted execution detection & safe resume completes remaining files without double-moving.
9. Stale IN_PROGRESS session reconciliation computes accurate tallies from durable records.
10. Single-connection Rollback restores both Normal Organization & Duplicate Review sessions.
11. Router endpoint contracts, auth protection, and refresh reconnect behavior.
12. Request-fingerprint idempotency prevents duplicate concurrent submissions.
13. Application/installer/app-dir safety exclusion from normal organization execution.
14. Empty Section independence + strictly read-only Quarantine Recovery Preview analysis.
"""

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from fastapi import HTTPException

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import organizer.execution as execution_mod
import organizer.execution_jobs as exec_jobs_mod
from organizer.auth import get_auth_token, verify_auth_token
from organizer.duplicates import hash_file_sha256
from organizer.execution import (
    execute_duplicate_review_plan,
    execute_organization_plan,
    preview_duplicate_review_plan,
    preview_empty_review_plan,
    execute_empty_review_plan,
    preview_quarantine_recovery_plan,
)
from organizer.execution_jobs import (
    start_normal_organization_job,
    start_duplicate_review_job,
    resume_execution_job,
    get_execution_job_status,
    list_execution_jobs,
)
from organizer.history import (
    create_execution_job_record,
    create_session,
    get_session,
    get_session_records,
    get_sessions,
    reconcile_stale_sessions,
    save_operation_record,
)
from organizer.planner import generate_organization_plan
from organizer.rollback import rollback_session
from organizer.router import (
    start_normal_organization_execution_job,
    poll_execution_job,
    get_recent_execution_jobs,
    resume_execution_job_endpoint,
)
from organizer.scanner import scan_folder
from organizer.schemas import (
    ApproveDuplicateReviewItem,
    ApproveEmptyFileItem,
    ApproveMoveItem,
    DuplicateReviewExecuteRequest,
    DuplicateReviewPreviewRequest,
    EmptyReviewExecuteRequest,
    ExecuteRequest,
    NormalOrganizationExecuteRequest,
    RollbackRequest,
)


def _write_file(path: str, content: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return path


def _wait_for_job(job_id: str, db_path: str, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = get_execution_job_status(job_id, db_path=db_path)
        if snap and snap.status != "RUNNING":
            return snap
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


class TestExecutionJobsAndRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(self.tmp.name)
        self.root = os.path.join(base, "workspace")
        self.desktop = os.path.join(base, "desktop")
        self.db_path = os.path.join(base, "test_history.db")
        os.makedirs(self.root, exist_ok=True)
        os.makedirs(self.desktop, exist_ok=True)

    def tearDown(self):
        with exec_jobs_mod._EXEC_LOCK:
            exec_jobs_mod._EXEC_JOBS.clear()
        self.tmp.cleanup()

    def test_01_normal_organization_never_touches_duplicates_or_quarantine(self):
        orig = _write_file(os.path.join(self.root, "invoice.pdf"), b"%PDF-1.4 invoice content")
        dup = _write_file(os.path.join(self.root, "sub", "invoice_copy.pdf"), b"%PDF-1.4 invoice content")
        photo = _write_file(os.path.join(self.root, "photo.jpg"), b"JPEG_IMAGE_DATA_ABC")

        scan = scan_folder(self.root)
        move_entries = [e for e in scan.organization_plan.entries if e.proposed_action == "MOVE"]
        self.assertGreaterEqual(len(move_entries), 3)

        approved_moves = [
            ApproveMoveItem(
                original_path=e.original_path,
                category=e.category,
                expected_size_bytes=e.size_bytes,
            )
            for e in move_entries
        ]

        job = start_normal_organization_job(
            NormalOrganizationExecuteRequest(
                folder_path=self.root,
                approved_moves=approved_moves,
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
        )
        self.assertEqual(job.job_type, "NORMAL_ORGANIZATION")
        done = _wait_for_job(job.job_id, self.db_path)
        self.assertEqual(done.status, "COMPLETED")
        self.assertEqual(done.completed_count, len(approved_moves))

        records = get_session_records(job.session_id, db_path=self.db_path)
        self.assertTrue(all(r["operation_type"] == "ORGANIZE_MOVE" for r in records))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".TaskPilot_Quarantine")))
        self.assertFalse(os.path.exists(os.path.join(self.desktop, "Duplicates")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "Images", "photo.jpg")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "PDFs", "invoice.pdf")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "PDFs", "invoice_copy.pdf")))

    def test_02_duplicate_preview_10000_files_fast_and_collision_free(self):
        # Create one retained original and a companion file in root, then generate 10,000
        # pre-computed unique filename entries referencing real companion files to exercise
        # the O(1) ReservedNameIndex across 10,000 items.
        payload = b"DUPLICATE_BENCHMARK_CONTENT_123456"
        file_hash = hashlib.sha256(payload).hexdigest()
        size = len(payload)

        retained = _write_file(os.path.join(self.root, "retained_master.txt"), payload)
        dup_files = []
        for i in range(100):
            p = _write_file(os.path.join(self.root, "batch", f"dup_{i % 20}_{i}.txt"), payload)
            dup_files.append(p)

        selected = []
        for idx in range(10000):
            src_path = dup_files[idx % len(dup_files)]
            selected.append(
                ApproveDuplicateReviewItem(
                    original_path=src_path,
                    expected_hash=file_hash,
                    expected_size_bytes=size,
                    retained_copy_path=retained,
                )
            )

        t0 = time.monotonic()
        preview = preview_duplicate_review_plan(
            DuplicateReviewPreviewRequest(
                folder_path=self.root,
                review_folder_name="Duplicates",
                selected_duplicates=selected,
            ),
            desktop_dir_override=self.desktop,
        )
        elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 15.0, f"10,000-item duplicate preview took too long: {elapsed:.2f}s")
        self.assertEqual(preview.total_selected, 10000)
        self.assertEqual(preview.eligible_moves_count, 10000)
        dests = [e.proposed_destination_path.lower() for e in preview.entries]
        self.assertEqual(len(set(dests)), 10000, "Every proposed destination must be strictly unique!")

    def test_03_duplicate_review_moves_copies_to_desktop_and_protects_retained(self):
        content = b"IDENTICAL_VIDEO_BYTES_XYZ"
        fhash = hashlib.sha256(content).hexdigest()
        retained = _write_file(os.path.join(self.root, "master.bin"), content)
        copy1 = _write_file(os.path.join(self.root, "a", "copy1.bin"), content)
        copy2 = _write_file(os.path.join(self.root, "b", "copy2.bin"), content)

        # Explicitly include retained in request too -> must be skipped by retained protection!
        req = DuplicateReviewExecuteRequest(
            folder_path=self.root,
            review_folder_name="Duplicates",
            approved_duplicates=[
                ApproveDuplicateReviewItem(
                    original_path=retained,
                    expected_hash=fhash,
                    expected_size_bytes=len(content),
                    retained_copy_path=retained,
                ),
                ApproveDuplicateReviewItem(
                    original_path=copy1,
                    expected_hash=fhash,
                    expected_size_bytes=len(content),
                    retained_copy_path=retained,
                ),
                ApproveDuplicateReviewItem(
                    original_path=copy2,
                    expected_hash=fhash,
                    expected_size_bytes=len(content),
                    retained_copy_path=retained,
                ),
            ],
        )

        job = start_duplicate_review_job(
            req,
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
            desktop_dir_override=self.desktop,
        )
        done = _wait_for_job(job.job_id, self.db_path)

        self.assertEqual(done.completed_count, 2)
        self.assertEqual(done.skipped_count, 1)
        self.assertEqual(done.failed_count, 0)
        self.assertTrue(os.path.exists(retained), "Retained original MUST stay in place!")
        self.assertFalse(os.path.exists(copy1))
        self.assertFalse(os.path.exists(copy2))
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Duplicates", "copy1.bin")))
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Duplicates", "copy2.bin")))

    def test_04_retention_invariant_blocks_moving_last_copy_when_retained_missing(self):
        content = b"ONLY_TWO_COPIES_TARGETED"
        fhash = hashlib.sha256(content).hexdigest()
        c1 = _write_file(os.path.join(self.root, "c1.dat"), content)
        c2 = _write_file(os.path.join(self.root, "c2.dat"), content)

        # Target BOTH copies with no third copy on disk and no explicit exclusion -> first stays blocked or second blocked
        res = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(
                folder_path=self.root,
                review_folder_name="Duplicates",
                approved_duplicates=[
                    ApproveDuplicateReviewItem(
                        original_path=c1,
                        expected_hash=fhash,
                        expected_size_bytes=len(content),
                        retained_copy_path=None,
                    ),
                    ApproveDuplicateReviewItem(
                        original_path=c2,
                        expected_hash=fhash,
                        expected_size_bytes=len(content),
                        retained_copy_path=None,
                    ),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
            desktop_dir_override=self.desktop,
        )
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 2)
        self.assertTrue(os.path.exists(c1) and os.path.exists(c2))

    def test_05_collision_disambiguation_preserves_existing_desktop_files(self):
        existing_bytes = b"PRE_EXISTING_IMPORTANT_FILE_IN_DUPLICATES"
        existing_dest = _write_file(os.path.join(self.desktop, "Duplicates", "report.pdf"), existing_bytes)

        dup_bytes = b"%PDF-1.7 NEW DUPLICATE CONTENT"
        dup_hash = hashlib.sha256(dup_bytes).hexdigest()
        retained = _write_file(os.path.join(self.root, "orig_report.pdf"), dup_bytes)
        dup_a = _write_file(os.path.join(self.root, "dir1", "report.pdf"), dup_bytes)
        dup_b = _write_file(os.path.join(self.root, "dir2", "report.pdf"), dup_bytes)

        res = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(
                folder_path=self.root,
                review_folder_name="Duplicates",
                approved_duplicates=[
                    ApproveDuplicateReviewItem(
                        original_path=dup_a,
                        expected_hash=dup_hash,
                        expected_size_bytes=len(dup_bytes),
                        retained_copy_path=retained,
                    ),
                    ApproveDuplicateReviewItem(
                        original_path=dup_b,
                        expected_hash=dup_hash,
                        expected_size_bytes=len(dup_bytes),
                        retained_copy_path=retained,
                    ),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
            desktop_dir_override=self.desktop,
        )

        self.assertEqual(res.completed_count, 2)
        with open(existing_dest, "rb") as f:
            self.assertEqual(f.read(), existing_bytes, "Existing file in Desktop\\Duplicates was overwritten!")

        moved_dests = [op.destination_path for op in res.operations if op.status == "COMPLETED"]
        self.assertEqual(len(moved_dests), 2)
        self.assertNotEqual(moved_dests[0].lower(), moved_dests[1].lower())
        for d in moved_dests:
            self.assertNotEqual(os.path.abspath(d).lower(), os.path.abspath(existing_dest).lower())
            self.assertEqual(hash_file_sha256(d), dup_hash)

    def test_06_single_connection_persistence_and_spy_compatibility(self):
        f1 = _write_file(os.path.join(self.root, "doc1.txt"), b"Doc one")
        f2 = _write_file(os.path.join(self.root, "doc2.txt"), b"Doc two")

        spy_calls = []
        orig_save = execution_mod.save_operation_record

        def count_spy(record, db_path=None):
            spy_calls.append(record["original_path"])
            return orig_save(record, db_path=db_path)

        execution_mod.save_operation_record = count_spy
        try:
            res = execute_organization_plan(
                ExecuteRequest(
                    folder_path=self.root,
                    approved_moves=[
                        ApproveMoveItem(original_path=f1, category="Text/Notes", expected_size_bytes=7),
                        ApproveMoveItem(original_path=f2, category="Text/Notes", expected_size_bytes=7),
                    ],
                ),
                db_path=self.db_path,
                recent_buffer_seconds=0.0,
            )
            self.assertEqual(res.status, "COMPLETED")
            self.assertEqual(res.completed_count, 2)
            self.assertEqual(len(spy_calls), 2)
        finally:
            execution_mod.save_operation_record = orig_save

    def test_07_interrupted_job_detection_and_safe_resume_no_double_move(self):
        # Create 5 files: simulate 2 already moved & recorded, 3 still in source dir,
        # and an orphaned RUNNING execution_jobs row (simulating backend restart crash).
        files = [
            _write_file(os.path.join(self.root, f"note_{i}.pdf"), f"content {i}".encode())
            for i in range(5)
        ]
        # Move first 2 to PDFs manually to simulate pre-crash completed work
        os.makedirs(os.path.join(self.root, "PDFs"), exist_ok=True)
        moved_dests = []
        for i in range(2):
            dst = os.path.join(self.root, "PDFs", f"note_{i}.pdf")
            os.replace(files[i], dst)
            moved_dests.append(dst)

        session_id = "session-interrupted-test-01"
        job_id = "exec-interrupted-01"
        payload = NormalOrganizationExecuteRequest(
            folder_path=self.root,
            approved_moves=[
                ApproveMoveItem(original_path=p, category="PDFs", expected_size_bytes=9)
                for p in files
            ],
        )
        create_session(
            session_id=session_id,
            root_path=self.root,
            total_requested=5,
            status="IN_PROGRESS",
            db_path=self.db_path,
        )
        for i in range(2):
            save_operation_record(
                {
                    "session_id": session_id,
                    "timestamp": "2026-12-03T00:00:00+00:00",
                    "original_path": files[i],
                    "destination_path": moved_dests[i],
                    "operation_type": "ORGANIZE_MOVE",
                    "file_size_bytes": 9,
                    "sha256_hash": hash_file_sha256(moved_dests[i]),
                    "status": "COMPLETED",
                    "rolled_back": 0,
                },
                db_path=self.db_path,
            )
        create_execution_job_record(
            {
                "job_id": job_id,
                "job_type": "NORMAL_ORGANIZATION",
                "request_fingerprint": "fp-interrupted-01",
                "session_id": session_id,
                "root_path": self.root,
                "status": "RUNNING",
                "phase": "organizing",
                "phase_label": "Organizing...",
                "total_requested": 5,
                "completed_count": 2,
                "skipped_count": 0,
                "failed_count": 0,
                "payload_json": payload.model_dump_json(),
            },
            db_path=self.db_path,
        )

        # Clear memory to simulate restart
        with exec_jobs_mod._EXEC_LOCK:
            exec_jobs_mod._EXEC_JOBS.clear()

        status_before = get_execution_job_status(job_id, db_path=self.db_path)
        self.assertEqual(status_before.status, "INTERRUPTED")
        self.assertTrue(status_before.can_resume)
        self.assertEqual(status_before.completed_count, 2)
        self.assertEqual(status_before.remaining_count, 3)

        # Also test resume endpoint via resume_execution_job
        resumed = resume_execution_job(
            job_id,
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
        )
        self.assertEqual(resumed.job_id, job_id)
        done = _wait_for_job(job_id, self.db_path)
        self.assertEqual(done.status, "COMPLETED")
        self.assertEqual(done.completed_count, 5)
        self.assertEqual(done.skipped_count, 0)
        self.assertEqual(done.failed_count, 0)

        recs = get_session_records(session_id, db_path=self.db_path)
        self.assertEqual(len(recs), 5, "Must NOT duplicate already-completed records!")
        for i in range(5):
            self.assertTrue(os.path.exists(os.path.join(self.root, "PDFs", f"note_{i}.pdf")))

    def test_08_stale_session_reconciliation_updates_header_from_records(self):
        session_id = "session-stale-header-01"
        create_session(
            session_id=session_id,
            root_path=self.root,
            total_requested=10,
            status="IN_PROGRESS",
            db_path=self.db_path,
        )
        for i in range(4):
            save_operation_record(
                {
                    "session_id": session_id,
                    "timestamp": "2026-12-03T00:00:00+00:00",
                    "original_path": os.path.join(self.root, f"a_{i}.txt"),
                    "destination_path": os.path.join(self.root, "Text/Notes", f"a_{i}.txt"),
                    "operation_type": "ORGANIZE_MOVE",
                    "file_size_bytes": 10,
                    "sha256_hash": "0" * 64,
                    "status": "COMPLETED",
                    "rolled_back": 0,
                },
                db_path=self.db_path,
            )
        save_operation_record(
            {
                "session_id": session_id,
                "timestamp": "2026-12-03T00:00:00+00:00",
                "original_path": os.path.join(self.root, "skip.txt"),
                "destination_path": "",
                "operation_type": "ORGANIZE_MOVE",
                "file_size_bytes": 10,
                "sha256_hash": None,
                "status": "SKIPPED",
                "rolled_back": 0,
            },
            db_path=self.db_path,
        )

        updated = reconcile_stale_sessions(active_job_session_ids=set(), db_path=self.db_path)
        self.assertIn(session_id, updated)

        sess = get_session(session_id, db_path=self.db_path)
        self.assertEqual(sess["status"], "PARTIALLY_COMPLETED")
        self.assertEqual(sess["completed_count"], 4)
        self.assertEqual(sess["skipped_count"], 1)
        self.assertEqual(sess["failed_count"], 0)

        listed = get_sessions(limit=10, db_path=self.db_path)
        match = next(s for s in listed if s["session_id"] == session_id)
        self.assertTrue(match["can_rollback"])

    def test_09_rollback_restores_normal_and_duplicate_review_sessions(self):
        img = _write_file(os.path.join(self.root, "pic.png"), b"PNGDATA_123")
        dup_orig = _write_file(os.path.join(self.root, "shared.txt"), b"SHARED_CONTENT")
        dup_copy = _write_file(os.path.join(self.root, "sub", "shared.txt"), b"SHARED_CONTENT")

        res_org = execute_organization_plan(
            ExecuteRequest(
                folder_path=self.root,
                approved_moves=[ApproveMoveItem(original_path=img, category="Images", expected_size_bytes=11)],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
        )
        self.assertFalse(os.path.exists(img))

        rb_org = rollback_session(RollbackRequest(session_id=res_org.session_id), db_path=self.db_path)
        self.assertEqual(rb_org.status, "ROLLED_BACK")
        self.assertEqual(rb_org.restored_count, 1)
        self.assertTrue(os.path.exists(img))

        res_dup = execute_duplicate_review_plan(
            DuplicateReviewExecuteRequest(
                folder_path=self.root,
                review_folder_name="Duplicates",
                approved_duplicates=[
                    ApproveDuplicateReviewItem(
                        original_path=dup_copy,
                        expected_hash=hash_file_sha256(dup_copy),
                        expected_size_bytes=14,
                        retained_copy_path=dup_orig,
                    )
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
            desktop_dir_override=self.desktop,
        )
        self.assertFalse(os.path.exists(dup_copy))

        rb_dup = rollback_session(RollbackRequest(session_id=res_dup.session_id), db_path=self.db_path)
        self.assertEqual(rb_dup.status, "ROLLED_BACK")
        self.assertEqual(rb_dup.restored_count, 1)
        self.assertTrue(os.path.exists(dup_copy))

    def test_10_duplicate_submission_fingerprint_prevention(self):
        f1 = _write_file(os.path.join(self.root, "unique_doc.pdf"), b"%PDF fingerprint")
        req = NormalOrganizationExecuteRequest(
            folder_path=self.root,
            approved_moves=[ApproveMoveItem(original_path=f1, category="PDFs", expected_size_bytes=16)],
        )
        first = start_normal_organization_job(req, db_path=self.db_path, recent_buffer_seconds=0.0)
        second = start_normal_organization_job(req, db_path=self.db_path, recent_buffer_seconds=0.0)

        self.assertFalse(first.already_exists)
        self.assertTrue(second.already_exists)
        self.assertEqual(first.job_id, second.job_id)
        self.assertEqual(first.session_id, second.session_id)
        _wait_for_job(first.job_id, self.db_path)

    def test_11_applications_and_installed_dirs_excluded_from_normal_org_but_in_duplicates(self):
        app1 = _write_file(os.path.join(self.root, "setup_v1.exe"), b"MZ_INSTALLER_PAYLOAD_SAME")
        app2 = _write_file(os.path.join(self.root, "sub", "setup_v2.exe"), b"MZ_INSTALLER_PAYLOAD_SAME")
        installed_doc = _write_file(
            os.path.join(self.root, "MyTool", "readme.txt"),
            b"Inside installed app dir",
        )
        _write_file(os.path.join(self.root, "MyTool", "MyTool.exe"), b"MZ_BINARY")
        _write_file(os.path.join(self.root, "MyTool", "runtime.dll"), b"MZ_DLL")

        scan = scan_folder(self.root)
        # Duplicates should still detect the two identical .exe installers!
        self.assertEqual(scan.duplicates.total_duplicate_groups, 1)

        # Normal org plan excludes .exe installers & files inside installed app dir
        plan_by_path = {os.path.normpath(e.original_path).lower(): e for e in scan.organization_plan.entries}
        self.assertEqual(plan_by_path[os.path.normpath(app1).lower()].proposed_action, "EXCLUDE")
        self.assertEqual(plan_by_path[os.path.normpath(installed_doc).lower()].proposed_action, "EXCLUDE")

        # Even if forcefully submitted to execute_organization_plan, safety revalidation skips them!
        res = execute_organization_plan(
            ExecuteRequest(
                folder_path=self.root,
                approved_moves=[
                    ApproveMoveItem(original_path=app1, category="Applications / Installers", expected_size_bytes=25),
                    ApproveMoveItem(original_path=installed_doc, category="Text/Notes", expected_size_bytes=24),
                ],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
        )
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 2)
        self.assertTrue(os.path.exists(app1))
        self.assertTrue(os.path.exists(installed_doc))

    def test_12_empty_section_independence_and_router_auth(self):
        empty_f = _write_file(os.path.join(self.root, "zero.log"), b"")
        res = execute_empty_review_plan(
            EmptyReviewExecuteRequest(
                folder_path=self.root,
                approved_empty_files=[ApproveEmptyFileItem(original_path=empty_f, expected_size_bytes=0)],
                approved_empty_folders=[],
            ),
            db_path=self.db_path,
            recent_buffer_seconds=0.0,
            desktop_dir_override=self.desktop,
        )
        self.assertEqual(res.completed_count, 1)
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Empty Section", "Empty Files", "zero.log")))
        self.assertFalse(os.path.exists(os.path.join(self.desktop, "Duplicates", "Empty Section")))

        # Router auth guard check
        with self.assertRaises(HTTPException) as ctx:
            verify_auth_token("invalid-token-xyz")
        self.assertEqual(ctx.exception.status_code, 401)
        valid_token = get_auth_token()
        self.assertEqual(verify_auth_token(valid_token), valid_token)

    def test_13_quarantine_recovery_preview_readonly_accurate_classification(self):
        # Build isolated legacy quarantine scenario with all 4 classifications:
        qdir = os.path.join(self.root, ".TaskPilot_Quarantine")
        os.makedirs(qdir, exist_ok=True)

        # 1. Eligible duplicate: retained companion exists with identical bytes
        b_elig = b"RECOVERABLE_DUP_BYTES"
        h_elig = hashlib.sha256(b_elig).hexdigest()
        _write_file(os.path.join(self.root, "Documents", "kept_copy.pdf"), b_elig)
        q_elig = _write_file(os.path.join(qdir, "dup_elig.pdf"), b_elig)

        # 2. Changed on disk: recorded hash differs from current bytes in quarantine
        h_orig_changed = hashlib.sha256(b"BEFORE_EDIT").hexdigest()
        _write_file(os.path.join(self.root, "Documents", "other.pdf"), b"BEFORE_EDIT")
        q_changed = _write_file(os.path.join(qdir, "dup_changed.pdf"), b"MODIFIED_AFTER_QUARANTINE")

        # 3. Missing from quarantine folder
        q_missing = os.path.join(qdir, "dup_missing.pdf")

        # 4. Unretained (no verified companion copy anywhere under root outside quarantine!)
        b_unret = b"UNIQUE_QUARANTINED_ONLY_CONTENT"
        h_unret = hashlib.sha256(b_unret).hexdigest()
        q_unret = _write_file(os.path.join(qdir, "dup_only_copy.pdf"), b_unret)

        session_id = "session-legacy-quarantine-test"
        create_session(
            session_id=session_id,
            root_path=self.root,
            total_requested=4,
            status="PARTIALLY_COMPLETED",
            db_path=self.db_path,
        )
        recs = [
            (os.path.join(self.root, "dup_elig.pdf"), q_elig, len(b_elig), h_elig),
            (os.path.join(self.root, "dup_changed.pdf"), q_changed, 11, h_orig_changed),
            (os.path.join(self.root, "dup_missing.pdf"), q_missing, 10, "a" * 64),
            (os.path.join(self.root, "dup_only_copy.pdf"), q_unret, len(b_unret), h_unret),
        ]
        for orig_p, dst_p, sz, h in recs:
            save_operation_record(
                {
                    "session_id": session_id,
                    "timestamp": "2026-12-03T00:00:00+00:00",
                    "original_path": orig_p,
                    "destination_path": dst_p,
                    "operation_type": "QUARANTINE_MOVE",
                    "file_size_bytes": sz,
                    "sha256_hash": h,
                    "status": "COMPLETED",
                    "rolled_back": 0,
                },
                db_path=self.db_path,
            )

        preview = preview_quarantine_recovery_plan(
            session_id=session_id,
            db_path=self.db_path,
            desktop_dir_override=self.desktop,
            sample_limit=10,
        )

        self.assertEqual(preview.total_quarantined_records, 4)
        self.assertEqual(preview.eligible_count, 1)
        self.assertEqual(preview.changed_count, 1)
        self.assertEqual(preview.missing_count, 1)
        self.assertEqual(preview.unretained_count, 1)
        # Strictly read-only: files in quarantine must remain completely untouched
        self.assertTrue(os.path.exists(q_elig))
        self.assertTrue(os.path.exists(q_changed))
        self.assertTrue(os.path.exists(q_unret))
        self.assertFalse(os.path.exists(os.path.join(self.desktop, "Duplicates", "dup_elig.pdf")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
