"""
TaskPilot File Organizer - Persistent Background Execution Job Manager
----------------------------------------------------------------------
Executes approved Normal Organization and Duplicate Review operations asynchronously
in daemon threads with:
- Immediate job_id return and non-blocking progress polling (speed, remaining, stage, errors).
- Request-fingerprint idempotency preventing duplicate submissions of active/completed batches.
- SQLite durability and safe partial recovery/resumption without double-moving files.
"""

import hashlib
import json
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Dict, Any, List, Optional, Set

from pathlib import Path
from local_data.authz import UNSCOPED, OwnerScope, current_scope
from local_data.identity import current_local_user_id
from .execution import execute_organization_plan, execute_duplicate_review_plan
from .rollback import rollback_session
from .history import (
    create_execution_job_record,
    create_session,
    find_existing_job_by_fingerprint,
    get_execution_job_record,
    get_session,
    get_session_records,
    get_session_rollback_progress,
    list_execution_job_records,
    reconcile_stale_sessions,
    update_execution_job_record,
)
from .scanner import validate_folder_path
from .schemas import (
    DuplicateReviewExecuteRequest,
    ExecuteRequest,
    ExecutionJobStartResponse,
    ExecutionJobStatusResponse,
    NormalOrganizationExecuteRequest,
    RollbackRequest,
)
from .utils import (
    get_central_duplicates_dir,
    resolve_windows_desktop_path,
    validate_review_folder_name,
)

_EXEC_LOCK = threading.Lock()
_EXEC_JOBS: Dict[str, Dict[str, Any]] = {}

# Phase 2B: another account is already running this exact batch on these files. Running
# it twice at once is refused, without revealing the other job.
_BUSY_ELSEWHERE = "A matching operation on these files is already running. Try again when it finishes."


def get_active_job_session_ids() -> Set[str]:
    """Returns session IDs belonging to currently active in-memory execution threads."""
    with _EXEC_LOCK:
        return {
            j["session_id"]
            for j in _EXEC_JOBS.values()
            if j.get("status") == "RUNNING" and j.get("session_id")
        }


def compute_request_fingerprint(job_type: str, folder_path: str, items_keys: List[str]) -> str:
    """Computes a deterministic SHA-256 fingerprint for idempotent duplicate-submission checks."""
    h = hashlib.sha256()
    h.update(job_type.encode("utf-8"))
    h.update(b"|")
    h.update(os.path.normcase(os.path.abspath(folder_path)).encode("utf-8"))
    for key in sorted(items_keys):
        h.update(b"|")
        h.update(key.encode("utf-8", errors="ignore"))
    return h.hexdigest()


def _sync_job_from_progress(job_id: str, update: Dict[str, Any], db_path: Optional[str]) -> None:
    now_mono = time.monotonic()
    should_flush_db = False
    snapshot = None
    with _EXEC_LOCK:
        job = _EXEC_JOBS.get(job_id)
        if not job or job["status"] != "RUNNING":
            return
        for key in (
            "phase",
            "phase_label",
            "completed_count",
            "skipped_count",
            "failed_count",
            "processed_count",
            "recent_errors",
        ):
            if key in update and update[key] is not None:
                job[key] = update[key]
        if now_mono - job.get("last_db_flush", 0.0) >= 1.5:
            job["last_db_flush"] = now_mono
            should_flush_db = True
            snapshot = (
                job["status"],
                job["phase"],
                job["phase_label"],
                job["completed_count"],
                job["skipped_count"],
                job["failed_count"],
            )
    if should_flush_db and snapshot:
        try:
            update_execution_job_record(
                job_id=job_id,
                status=snapshot[0],
                phase=snapshot[1],
                phase_label=snapshot[2],
                completed_count=snapshot[3],
                skipped_count=snapshot[4],
                failed_count=snapshot[5],
                db_path=db_path,
            )
        except Exception:
            pass


def _sync_rollback_from_progress(job_id: str, update: Dict[str, Any], db_path: Optional[str]) -> None:
    now_mono = time.monotonic()
    should_flush_db = False
    snapshot = None
    with _EXEC_LOCK:
        job = _EXEC_JOBS.get(job_id)
        if not job or job["status"] != "RUNNING":
            return
        if "phase" in update and update["phase"] is not None:
            job["phase"] = update["phase"]
        if "phase_label" in update and update["phase_label"] is not None:
            job["phase_label"] = update["phase_label"]
        if "cumulative_rolled_back" in update and update["cumulative_rolled_back"] is not None:
            job["completed_count"] = update["cumulative_rolled_back"]
        if "skipped_count" in update and update["skipped_count"] is not None:
            job["skipped_count"] = update["skipped_count"]
        if "failed_count" in update and update["failed_count"] is not None:
            job["failed_count"] = update["failed_count"]
        if "processed_this_run" in update and update["processed_this_run"] is not None:
            job["run_processed"] = update["processed_this_run"]
        if "recent_errors" in update and update["recent_errors"] is not None:
            job["recent_errors"] = update["recent_errors"]
        job["processed_count"] = min(
            job["total_requested"],
            job["completed_count"] + job["skipped_count"] + job["failed_count"],
        )
        if now_mono - job.get("last_db_flush", 0.0) >= 1.5:
            job["last_db_flush"] = now_mono
            should_flush_db = True
            snapshot = (
                job["status"],
                job["phase"],
                job["phase_label"],
                job["completed_count"],
                job["skipped_count"],
                job["failed_count"],
            )
    if should_flush_db and snapshot:
        try:
            update_execution_job_record(
                job_id=job_id,
                status=snapshot[0],
                phase=snapshot[1],
                phase_label=snapshot[2],
                completed_count=snapshot[3],
                skipped_count=snapshot[4],
                failed_count=snapshot[5],
                db_path=db_path,
            )
        except Exception:
            pass


def _finalize_job_memory_and_db(
    job_id: str,
    status: str,
    phase: str,
    phase_label: str,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    elapsed: float,
    error_message: Optional[str] = None,
    result: Any = None,
    rollback_result: Any = None,
    db_path: Optional[str] = None,
) -> None:
    try:
        update_execution_job_record(
            job_id=job_id,
            status=status,
            phase=phase,
            phase_label=phase_label,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            error_message=error_message,
            db_path=db_path,
        )
    except Exception:
        pass
    with _EXEC_LOCK:
        job = _EXEC_JOBS.get(job_id)
        if job:
            job["status"] = status
            job["phase"] = phase
            job["phase_label"] = phase_label
            job["completed_count"] = completed_count
            job["skipped_count"] = skipped_count
            job["failed_count"] = failed_count
            job["processed_count"] = min(
                job["total_requested"],
                completed_count + skipped_count + failed_count,
            )
            job["finished_elapsed"] = elapsed
            job["error"] = error_message
            job["result"] = result
            job["rollback_result"] = rollback_result


def start_normal_organization_job(
    request: NormalOrganizationExecuteRequest,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
) -> ExecutionJobStartResponse:
    """Starts an idempotent background job executing ONLY approved category moves (ORGANIZE_MOVE)."""
    scope = current_scope()
    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)
    moves = request.approved_moves or []
    if not moves:
        raise ValueError("No category moves were approved for normal organization.")

    fingerprint = compute_request_fingerprint(
        "NORMAL_ORGANIZATION",
        norm_root,
        [f"{os.path.normcase(os.path.abspath(m.original_path))}::{m.category}" for m in moves],
    )

    with _EXEC_LOCK:
        for active in _EXEC_JOBS.values():
            if active["request_fingerprint"] == fingerprint and active["status"] == "RUNNING":
                if not scope.allows(active.get("user_id")):
                    raise ValueError(_BUSY_ELSEWHERE)
                return ExecutionJobStartResponse(
                    job_id=active["job_id"],
                    job_type="NORMAL_ORGANIZATION",
                    session_id=active["session_id"],
                    folder_path=norm_root,
                    status="RUNNING",
                    already_exists=True,
                    message="This organization batch is already executing in the background.",
                )

    existing = find_existing_job_by_fingerprint(fingerprint, db_path=db_path, owner=scope)
    if existing:
        return ExecutionJobStartResponse(
            job_id=existing["job_id"],
            job_type=existing["job_type"],
            session_id=existing["session_id"],
            folder_path=existing["root_path"],
            status=existing["status"],
            already_exists=True,
            message="Duplicate submission prevented: this exact approved batch is already running or completed.",
        )

    job_id = f"exec-{uuid.uuid4().hex[:10]}"
    session_id = f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_mono = time.monotonic()

    session_meta = json.dumps({"operation_type": "NORMAL_ORGANIZATION", "job_id": job_id})
    create_session(
        session_id=session_id,
        root_path=norm_root,
        total_requested=len(moves),
        status="IN_PROGRESS",
        summary_json=session_meta,
        db_path=db_path,
    )
    create_execution_job_record(
        {
            "job_id": job_id,
            "job_type": "NORMAL_ORGANIZATION",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "root_path": norm_root,
            "status": "RUNNING",
            "phase": "organizing",
            "phase_label": f"Organizing 0 / {len(moves):,} files...",
            "total_requested": len(moves),
            "payload_json": request.model_dump_json(),
        },
        db_path=db_path,
    )

    with _EXEC_LOCK:
        _EXEC_JOBS[job_id] = {
            "job_id": job_id,
            "job_type": "NORMAL_ORGANIZATION",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "folder_path": norm_root,
            "status": "RUNNING",
            "phase": "organizing",
            "phase_label": f"Organizing 0 / {len(moves):,} files...",
            "total_requested": len(moves),
            "completed_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "processed_count": 0,
            "recent_errors": [],
            "started_mono": now_mono,
            "finished_elapsed": None,
            "last_db_flush": now_mono,
            "error": None,
            "result": None,
        }

    def _worker() -> None:
        try:
            res = execute_organization_plan(
                ExecuteRequest(
                    folder_path=norm_root,
                    approved_moves=moves,
                    approved_quarantines=[],
                ),
                db_path=db_path,
                recent_buffer_seconds=recent_buffer_seconds,
                progress_callback=lambda upd: _sync_job_from_progress(job_id, upd, db_path),
                existing_session_id=session_id,
            )
            elapsed = round(time.monotonic() - now_mono, 3)
            label = (
                f"Normal organization {res.status.lower().replace('_', ' ')}: "
                f"{res.completed_count:,} moved, {res.skipped_count:,} skipped, {res.failed_count:,} failed."
            )
            _finalize_job_memory_and_db(
                job_id=job_id,
                status=res.status,
                phase="completed",
                phase_label=label,
                completed_count=res.completed_count,
                skipped_count=res.skipped_count,
                failed_count=res.failed_count,
                elapsed=elapsed,
                error_message=None,
                result=res,
                db_path=db_path,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - now_mono, 3)
            sess = get_session(session_id, db_path=db_path) or {}
            _finalize_job_memory_and_db(
                job_id=job_id,
                status="FAILED",
                phase="failed",
                phase_label="Normal organization failed.",
                completed_count=sess.get("completed_count", 0),
                skipped_count=sess.get("skipped_count", 0),
                failed_count=sess.get("failed_count", 0),
                elapsed=elapsed,
                error_message=str(exc),
                result=None,
                db_path=db_path,
            )

    threading.Thread(target=_worker, name=f"taskpilot-{job_id}", daemon=True).start()
    return ExecutionJobStartResponse(
        job_id=job_id,
        job_type="NORMAL_ORGANIZATION",
        session_id=session_id,
        folder_path=norm_root,
        status="RUNNING",
        already_exists=False,
        message="Normal organization background job started.",
    )


def start_duplicate_review_job(
    request: DuplicateReviewExecuteRequest,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
    desktop_dir_override: Optional[str] = None,
) -> ExecutionJobStartResponse:
    """Starts an idempotent background job moving duplicates to Desktop\\Duplicates."""
    scope = current_scope()
    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)
    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_dir_override)
    review_folder = validate_review_folder_name(request.review_folder_name, str(desktop_dir))
    if review_folder.lower() != "duplicates":
        raise ValueError("Duplicate review destination must be the central 'Desktop\\Duplicates' folder.")
    norm_review_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)

    approved = request.approved_duplicates or []
    if not approved:
        raise ValueError("No duplicate files were approved to move to Desktop\\Duplicates.")

    fingerprint = compute_request_fingerprint(
        "DUPLICATE_REVIEW",
        norm_root,
        [f"{os.path.normcase(os.path.abspath(d.original_path))}::{d.expected_hash.lower()}" for d in approved],
    )

    with _EXEC_LOCK:
        for active in _EXEC_JOBS.values():
            if active["request_fingerprint"] == fingerprint and active["status"] == "RUNNING":
                if not scope.allows(active.get("user_id")):
                    raise ValueError(_BUSY_ELSEWHERE)
                return ExecutionJobStartResponse(
                    job_id=active["job_id"],
                    job_type="DUPLICATE_REVIEW",
                    session_id=active["session_id"],
                    folder_path=norm_root,
                    status="RUNNING",
                    already_exists=True,
                    message="Duplicate review move is already executing in the background.",
                )

    existing = find_existing_job_by_fingerprint(fingerprint, db_path=db_path, owner=scope)
    if existing:
        return ExecutionJobStartResponse(
            job_id=existing["job_id"],
            job_type=existing["job_type"],
            session_id=existing["session_id"],
            folder_path=existing["root_path"],
            status=existing["status"],
            already_exists=True,
            message="Duplicate submission prevented: this duplicate review batch is already running or completed.",
        )

    job_id = f"exec-{uuid.uuid4().hex[:10]}"
    session_id = f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_mono = time.monotonic()

    session_meta = json.dumps(
        {
            "operation_type": "DUPLICATE_REVIEW_MOVE",
            "review_dir": norm_review_dir,
            "desktop_dir": str(desktop_dir),
            "job_id": job_id,
        }
    )
    create_session(
        session_id=session_id,
        root_path=norm_root,
        total_requested=len(approved),
        status="IN_PROGRESS",
        summary_json=session_meta,
        db_path=db_path,
    )
    create_execution_job_record(
        {
            "job_id": job_id,
            "job_type": "DUPLICATE_REVIEW",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "root_path": norm_root,
            "status": "RUNNING",
            "phase": "reviewing_duplicates",
            "phase_label": f"Moving duplicates to Desktop\\Duplicates (0 / {len(approved):,})...",
            "total_requested": len(approved),
            "payload_json": request.model_dump_json(),
        },
        db_path=db_path,
    )

    with _EXEC_LOCK:
        _EXEC_JOBS[job_id] = {
            "job_id": job_id,
            "job_type": "DUPLICATE_REVIEW",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "folder_path": norm_root,
            "status": "RUNNING",
            "phase": "reviewing_duplicates",
            "phase_label": f"Moving duplicates to Desktop\\Duplicates (0 / {len(approved):,})...",
            "total_requested": len(approved),
            "completed_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "processed_count": 0,
            "recent_errors": [],
            "started_mono": now_mono,
            "finished_elapsed": None,
            "last_db_flush": now_mono,
            "error": None,
            "result": None,
        }

    def _worker() -> None:
        try:
            res = execute_duplicate_review_plan(
                request,
                db_path=db_path,
                recent_buffer_seconds=recent_buffer_seconds,
                desktop_dir_override=desktop_dir_override,
                progress_callback=lambda upd: _sync_job_from_progress(job_id, upd, db_path),
                existing_session_id=session_id,
            )
            elapsed = round(time.monotonic() - now_mono, 3)
            label = (
                f"Duplicate review move {res.status.lower().replace('_', ' ')}: "
                f"{res.completed_count:,} moved, {res.skipped_count:,} skipped, {res.failed_count:,} failed."
            )
            _finalize_job_memory_and_db(
                job_id=job_id,
                status=res.status,
                phase="completed",
                phase_label=label,
                completed_count=res.completed_count,
                skipped_count=res.skipped_count,
                failed_count=res.failed_count,
                elapsed=elapsed,
                error_message=None,
                result=res,
                db_path=db_path,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - now_mono, 3)
            sess = get_session(session_id, db_path=db_path) or {}
            _finalize_job_memory_and_db(
                job_id=job_id,
                status="FAILED",
                phase="failed",
                phase_label="Duplicate review execution failed.",
                completed_count=sess.get("completed_count", 0),
                skipped_count=sess.get("skipped_count", 0),
                failed_count=sess.get("failed_count", 0),
                elapsed=elapsed,
                error_message=str(exc),
                result=None,
                db_path=db_path,
            )

    threading.Thread(target=_worker, name=f"taskpilot-{job_id}", daemon=True).start()
    return ExecutionJobStartResponse(
        job_id=job_id,
        job_type="DUPLICATE_REVIEW",
        session_id=session_id,
        folder_path=norm_root,
        status="RUNNING",
        already_exists=False,
        message="Duplicate review background job started.",
    )


def start_rollback_job(
    request: RollbackRequest,
    db_path: Optional[str] = None,
    desktop_dir_override: Optional[str] = None,
) -> ExecutionJobStartResponse:
    """
    Starts a persistent, resumable background Rollback job for an executed/partial session.
    Reuses any currently running rollback job for the same session.
    """
    if not request.session_id or not request.session_id.strip():
        raise ValueError("Session ID is required for rollback.")

    session_id = request.session_id.strip()
    scope = current_scope()
    sess = get_session(session_id, db_path=db_path)
    if not sess:
        raise ValueError(f"Organization session '{session_id}' not found.")
    if sess["status"] == "ROLLED_BACK":
        raise ValueError(f"Session '{session_id}' has already been rolled back.")

    root_path = sess.get("root_path")
    if not root_path:
        raise ValueError(f"Organization session '{session_id}' has no recorded root path.")
    try:
        norm_root = str(Path(root_path).resolve())
    except Exception as exc:
        raise ValueError(f"Invalid session root path '{root_path}': {str(exc)}")
    if not os.path.exists(norm_root):
        raise ValueError(f"Session root folder '{norm_root}' no longer exists on disk.")

    prog = get_session_rollback_progress(session_id, db_path=db_path)
    prior_rolled_back = prog["rolled_back_total"]
    remaining_unreverted = prog["completed_unreverted"]
    total_eligible = prog["total_completed_eligible"]
    if remaining_unreverted == 0:
        raise ValueError(f"No active completed operations available to roll back in session '{session_id}'.")

    fingerprint = compute_request_fingerprint("ROLLBACK", norm_root, [session_id])

    with _EXEC_LOCK:
        for active in _EXEC_JOBS.values():
            if (
                active["job_type"] == "ROLLBACK"
                and active["session_id"] == session_id
                and active["status"] == "RUNNING"
            ):
                return ExecutionJobStartResponse(
                    job_id=active["job_id"],
                    job_type="ROLLBACK",
                    session_id=session_id,
                    folder_path=norm_root,
                    status="RUNNING",
                    already_exists=True,
                    message="Rollback for this session is already running in the background.",
                )

    existing = find_existing_job_by_fingerprint(fingerprint, db_path=db_path, owner=scope)
    if existing and existing.get("status") == "RUNNING":
        reconcile_stale_sessions(active_job_session_ids=get_active_job_session_ids(), db_path=db_path, owner=scope)
        refreshed = get_execution_job_record(existing["job_id"], db_path=db_path)
        if refreshed and refreshed["status"] == "RUNNING":
            return ExecutionJobStartResponse(
                job_id=refreshed["job_id"],
                job_type="ROLLBACK",
                session_id=session_id,
                folder_path=norm_root,
                status="RUNNING",
                already_exists=True,
                message="Rollback for this session is already running in the background.",
            )

    job_id = f"rb-{uuid.uuid4().hex[:10]}"
    now_mono = time.monotonic()
    initial_label = (
        f"Restoring {remaining_unreverted:,} files ({prior_rolled_back:,} previously restored)..."
        if prior_rolled_back > 0
        else f"Restoring 0 / {total_eligible:,} files..."
    )

    create_execution_job_record(
        {
            "job_id": job_id,
            "job_type": "ROLLBACK",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "root_path": norm_root,
            "status": "RUNNING",
            "phase": "rolling_back",
            "phase_label": initial_label,
            "total_requested": total_eligible,
            "completed_count": prior_rolled_back,
            "skipped_count": 0,
            "failed_count": 0,
            "payload_json": RollbackRequest(session_id=session_id).model_dump_json(),
        },
        db_path=db_path,
    )

    with _EXEC_LOCK:
        _EXEC_JOBS[job_id] = {
            "job_id": job_id,
            "job_type": "ROLLBACK",
            "request_fingerprint": fingerprint,
            "session_id": session_id,
            "user_id": current_local_user_id(),
            "folder_path": norm_root,
            "status": "RUNNING",
            "phase": "rolling_back",
            "phase_label": initial_label,
            "total_requested": total_eligible,
            "completed_count": prior_rolled_back,
            "skipped_count": 0,
            "failed_count": 0,
            "processed_count": prior_rolled_back,
            "run_processed": 0,
            "recent_errors": [],
            "started_mono": now_mono,
            "finished_elapsed": None,
            "last_db_flush": now_mono,
            "error": None,
            "result": None,
            "rollback_result": None,
        }

    def _rollback_worker() -> None:
        try:
            res = rollback_session(
                RollbackRequest(session_id=session_id),
                db_path=db_path,
                desktop_dir_override=desktop_dir_override,
                progress_callback=lambda upd: _sync_rollback_from_progress(job_id, upd, db_path),
                classify_conflicts_as_skipped=True,
                max_operations_in_response=1000,
            )
            elapsed = round(time.monotonic() - now_mono, 3)
            cum_rb = (
                res.cumulative_rolled_back_count
                if res.cumulative_rolled_back_count is not None
                else get_session_rollback_progress(session_id, db_path=db_path)["rolled_back_total"]
            )
            term_status = "ROLLED_BACK" if (res.status == "NOTHING_TO_ROLLBACK" and cum_rb > 0) else res.status
            label = (
                f"Rollback {term_status.lower().replace('_', ' ')}: "
                f"{cum_rb:,} cumulative restored ({res.restored_count:,} this run), "
                f"{res.skipped_count:,} skipped, {res.failed_count:,} failed."
            )
            _finalize_job_memory_and_db(
                job_id=job_id,
                status=term_status,
                phase="completed",
                phase_label=label,
                completed_count=cum_rb,
                skipped_count=res.skipped_count,
                failed_count=res.failed_count,
                elapsed=elapsed,
                error_message=None,
                result=None,
                rollback_result=res,
                db_path=db_path,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - now_mono, 3)
            rb_prog = get_session_rollback_progress(session_id, db_path=db_path)
            _finalize_job_memory_and_db(
                job_id=job_id,
                status="FAILED",
                phase="failed",
                phase_label="Rollback failed before completion (progress saved; safe to resume).",
                completed_count=rb_prog["rolled_back_total"],
                skipped_count=0,
                failed_count=0,
                elapsed=elapsed,
                error_message=str(exc),
                result=None,
                rollback_result=None,
                db_path=db_path,
            )

    threading.Thread(target=_rollback_worker, name=f"taskpilot-{job_id}", daemon=True).start()
    return ExecutionJobStartResponse(
        job_id=job_id,
        job_type="ROLLBACK",
        session_id=session_id,
        folder_path=norm_root,
        status="RUNNING",
        already_exists=False,
        message="Background rollback job started.",
    )


def resume_execution_job(
    job_id: str,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
    desktop_dir_override: Optional[str] = None,
) -> ExecutionJobStartResponse:
    """
    Explicit user-triggered resumption of an interrupted, failed, or partial job
    (supports NORMAL_ORGANIZATION, DUPLICATE_REVIEW, and ROLLBACK).
    """
    with _EXEC_LOCK:
        active = _EXEC_JOBS.get(job_id)
        if active and active["status"] == "RUNNING":
            return ExecutionJobStartResponse(
                job_id=job_id,
                job_type=active["job_type"],
                session_id=active["session_id"],
                folder_path=active["folder_path"],
                status="RUNNING",
                already_exists=True,
                message="Job is already running.",
            )

    job_row = get_execution_job_record(job_id, db_path=db_path)
    if not job_row:
        raise ValueError(f"Execution job '{job_id}' not found.")

    session_id = job_row["session_id"]
    sess = get_session(session_id, db_path=db_path)
    if not sess:
        raise ValueError(f"Linked session '{session_id}' not found.")

    if job_row["job_type"] == "ROLLBACK":
        if sess["status"] == "ROLLED_BACK":
            raise ValueError(f"Session '{session_id}' has already been completely rolled back.")
        rb_prog = get_session_rollback_progress(session_id, db_path=db_path)
        if rb_prog["completed_unreverted"] == 0:
            raise ValueError(f"No remaining files to restore in session '{session_id}'.")

        prior_completed = rb_prog["rolled_back_total"]
        prior_skipped = 0
        prior_failed = 0
        total_req = rb_prog["total_completed_eligible"]
        now_mono = time.monotonic()

        with _EXEC_LOCK:
            _EXEC_JOBS[job_id] = {
                "job_id": job_id,
                "job_type": "ROLLBACK",
                "request_fingerprint": job_row["request_fingerprint"],
                "session_id": session_id,
                "user_id": job_row.get("user_id"),
                "folder_path": job_row["root_path"],
                "status": "RUNNING",
                "phase": "resuming_rollback",
                "phase_label": (
                    f"Resuming rollback ({prior_completed:,} already restored, "
                    f"{rb_prog['completed_unreverted']:,} remaining)..."
                ),
                "total_requested": total_req,
                "completed_count": prior_completed,
                "skipped_count": 0,
                "failed_count": 0,
                "processed_count": prior_completed,
                "run_processed": 0,
                "recent_errors": [],
                "started_mono": now_mono,
                "finished_elapsed": None,
                "last_db_flush": now_mono,
                "error": None,
                "result": None,
                "rollback_result": None,
            }

        update_execution_job_record(
            job_id=job_id,
            status="RUNNING",
            phase="resuming_rollback",
            phase_label=f"Resuming rollback ({prior_completed:,} restored, {rb_prog['completed_unreverted']:,} remaining)...",
            completed_count=prior_completed,
            skipped_count=0,
            failed_count=0,
            error_message=None,
            db_path=db_path,
        )

        def _resume_rb_worker() -> None:
            try:
                res = rollback_session(
                    RollbackRequest(session_id=session_id),
                    db_path=db_path,
                    desktop_dir_override=desktop_dir_override,
                    progress_callback=lambda upd: _sync_rollback_from_progress(job_id, upd, db_path),
                    classify_conflicts_as_skipped=True,
                    max_operations_in_response=1000,
                )
                elapsed = round(time.monotonic() - now_mono, 3)
                cum_rb = (
                    res.cumulative_rolled_back_count
                    if res.cumulative_rolled_back_count is not None
                    else get_session_rollback_progress(session_id, db_path=db_path)["rolled_back_total"]
                )
                term_status = "ROLLED_BACK" if (res.status == "NOTHING_TO_ROLLBACK" and cum_rb > 0) else res.status
                label = (
                    f"Rollback {term_status.lower().replace('_', ' ')}: "
                    f"{cum_rb:,} cumulative restored ({res.restored_count:,} this run), "
                    f"{res.skipped_count:,} skipped, {res.failed_count:,} failed."
                )
                _finalize_job_memory_and_db(
                    job_id=job_id,
                    status=term_status,
                    phase="completed",
                    phase_label=label,
                    completed_count=cum_rb,
                    skipped_count=res.skipped_count,
                    failed_count=res.failed_count,
                    elapsed=elapsed,
                    error_message=None,
                    result=None,
                    rollback_result=res,
                    db_path=db_path,
                )
            except Exception as exc:
                elapsed = round(time.monotonic() - now_mono, 3)
                curr_prog = get_session_rollback_progress(session_id, db_path=db_path)
                _finalize_job_memory_and_db(
                    job_id=job_id,
                    status="FAILED",
                    phase="failed",
                    phase_label="Resumed rollback failed (progress saved; safe to resume).",
                    completed_count=curr_prog["rolled_back_total"],
                    skipped_count=0,
                    failed_count=0,
                    elapsed=elapsed,
                    error_message=str(exc),
                    result=None,
                    rollback_result=None,
                    db_path=db_path,
                )

        threading.Thread(target=_resume_rb_worker, name=f"taskpilot-resume-{job_id}", daemon=True).start()
        return ExecutionJobStartResponse(
            job_id=job_id,
            job_type="ROLLBACK",
            session_id=session_id,
            folder_path=job_row["root_path"],
            status="RUNNING",
            already_exists=False,
            message="Resuming remaining rollback operations safely.",
        )

    if sess["status"] == "ROLLED_BACK":
        raise ValueError("Cannot resume a session that has already been rolled back.")
    if not job_row.get("payload_json"):
        raise ValueError("Execution job payload is unavailable for resumption.")

    records = get_session_records(session_id, db_path=db_path)
    already_processed_lower: Set[str] = set()
    for r in records:
        if r["status"] in ("COMPLETED", "ROLLED_BACK", "SKIPPED"):
            p = r["original_path"]
            already_processed_lower.add(os.path.normpath(p).lower())
            try:
                from pathlib import Path as _Path
                already_processed_lower.add(str(_Path(p).resolve()).lower())
            except Exception:
                pass
    prior_completed = sum(1 for r in records if r["status"] in ("COMPLETED", "ROLLED_BACK"))
    prior_skipped = sum(1 for r in records if r["status"] == "SKIPPED")
    prior_failed = sum(1 for r in records if r["status"] == "FAILED")

    now_mono = time.monotonic()
    with _EXEC_LOCK:
        _EXEC_JOBS[job_id] = {
            "job_id": job_id,
            "job_type": job_row["job_type"],
            "request_fingerprint": job_row["request_fingerprint"],
            "session_id": session_id,
            "user_id": job_row.get("user_id"),
            "folder_path": job_row["root_path"],
            "status": "RUNNING",
            "phase": "resuming",
            "phase_label": f"Resuming remaining items ({prior_completed + prior_skipped:,} / {job_row['total_requested']:,} processed)...",
            "total_requested": job_row["total_requested"],
            "completed_count": prior_completed,
            "skipped_count": prior_skipped,
            "failed_count": prior_failed,
            "processed_count": prior_completed + prior_skipped + prior_failed,
            "recent_errors": [],
            "started_mono": now_mono,
            "finished_elapsed": None,
            "last_db_flush": now_mono,
            "error": None,
            "result": None,
        }

    update_execution_job_record(
        job_id=job_id,
        status="RUNNING",
        phase="resuming",
        phase_label="Resuming remaining operations...",
        completed_count=prior_completed,
        skipped_count=prior_skipped,
        failed_count=prior_failed,
        error_message=None,
        db_path=db_path,
    )

    def _resume_worker() -> None:
        try:
            if job_row["job_type"] == "NORMAL_ORGANIZATION":
                orig_req = NormalOrganizationExecuteRequest.model_validate_json(job_row["payload_json"])
                res = execute_organization_plan(
                    ExecuteRequest(
                        folder_path=orig_req.folder_path,
                        approved_moves=orig_req.approved_moves,
                        approved_quarantines=[],
                    ),
                    db_path=db_path,
                    recent_buffer_seconds=recent_buffer_seconds,
                    progress_callback=lambda upd: _sync_job_from_progress(job_id, upd, db_path),
                    existing_session_id=session_id,
                    skip_paths_lower=already_processed_lower,
                )
            elif job_row["job_type"] == "DUPLICATE_REVIEW":
                orig_req = DuplicateReviewExecuteRequest.model_validate_json(job_row["payload_json"])
                res = execute_duplicate_review_plan(
                    orig_req,
                    db_path=db_path,
                    recent_buffer_seconds=recent_buffer_seconds,
                    desktop_dir_override=desktop_dir_override,
                    progress_callback=lambda upd: _sync_job_from_progress(job_id, upd, db_path),
                    existing_session_id=session_id,
                    skip_paths_lower=already_processed_lower,
                )
            else:
                raise ValueError(f"Unsupported resumable job type: {job_row['job_type']}")

            elapsed = round(time.monotonic() - now_mono, 3)
            _finalize_job_memory_and_db(
                job_id=job_id,
                status=res.status,
                phase="completed",
                phase_label=res.message,
                completed_count=res.completed_count,
                skipped_count=res.skipped_count,
                failed_count=res.failed_count,
                elapsed=elapsed,
                error_message=None,
                result=res,
                db_path=db_path,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - now_mono, 3)
            curr_sess = get_session(session_id, db_path=db_path) or {}
            _finalize_job_memory_and_db(
                job_id=job_id,
                status="FAILED",
                phase="failed",
                phase_label="Resumed job failed.",
                completed_count=curr_sess.get("completed_count", prior_completed),
                skipped_count=curr_sess.get("skipped_count", prior_skipped),
                failed_count=curr_sess.get("failed_count", prior_failed),
                elapsed=elapsed,
                error_message=str(exc),
                result=None,
                db_path=db_path,
            )

    threading.Thread(target=_resume_worker, name=f"taskpilot-resume-{job_id}", daemon=True).start()
    return ExecutionJobStartResponse(
        job_id=job_id,
        job_type=job_row["job_type"],
        session_id=session_id,
        folder_path=job_row["root_path"],
        status="RUNNING",
        already_exists=False,
        message="Resuming remaining uncompleted operations safely.",
    )


def get_execution_job_status(
    job_id: str, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> Optional[ExecutionJobStatusResponse]:
    """
    Returns live progress for an active job or durable status from SQLite after a restart.
    Automatically detects and reconciles orphaned RUNNING jobs whose worker no longer exists.
    """
    with _EXEC_LOCK:
        job = _EXEC_JOBS.get(job_id)
        if job:
            elapsed = (
                job["finished_elapsed"]
                if job["finished_elapsed"] is not None
                else round(time.monotonic() - job["started_mono"], 2)
            )
            processed = job["processed_count"]
            total = job["total_requested"]
            remaining = max(0, total - processed)
            run_proc = job.get("run_processed", processed) if job["job_type"] == "ROLLBACK" else processed
            speed = round(run_proc / elapsed, 1) if elapsed > 0.05 and run_proc > 0 else 0.0
            resumable_statuses = (
                {"INTERRUPTED", "PARTIALLY_ROLLED_BACK", "FAILED"}
                if job["job_type"] == "ROLLBACK"
                else {"INTERRUPTED", "PARTIALLY_COMPLETED"}
            )
            if job["job_type"] == "ROLLBACK":
                rb_prog = get_session_rollback_progress(job["session_id"], db_path=db_path)
                remaining = rb_prog["completed_unreverted"] if job["status"] != "RUNNING" else remaining
                can_resume = job["status"] in resumable_statuses and rb_prog["completed_unreverted"] > 0
            else:
                can_resume = job["status"] in resumable_statuses and remaining > 0
            return ExecutionJobStatusResponse(
                job_id=job["job_id"],
                job_type=job["job_type"],
                session_id=job["session_id"],
                folder_path=job["folder_path"],
                status=job["status"],
                phase=job["phase"],
                phase_label=job["phase_label"],
                total_requested=total,
                processed_count=processed,
                remaining_count=remaining,
                completed_count=job["completed_count"],
                skipped_count=job["skipped_count"],
                failed_count=job["failed_count"],
                items_per_second=speed,
                elapsed_seconds=elapsed,
                recent_errors=list(job.get("recent_errors") or []),
                can_resume=can_resume,
                error=job["error"],
                result=job["result"],
                rollback_result=job.get("rollback_result"),
            )

    row = get_execution_job_record(job_id, db_path=db_path)
    if not row:
        return None

    # Orphaned RUNNING job after server restart -> reconcile cleanly without auto-resuming
    if row["status"] == "RUNNING":
        reconcile_stale_sessions(active_job_session_ids=get_active_job_session_ids(), db_path=db_path, owner=owner)
        row = get_execution_job_record(job_id, db_path=db_path) or row

    if row["job_type"] == "ROLLBACK":
        rb_prog = get_session_rollback_progress(row["session_id"], db_path=db_path)
        completed = rb_prog["rolled_back_total"]
        remaining = rb_prog["completed_unreverted"]
        total = max(row["total_requested"], rb_prog["total_completed_eligible"])
        processed = min(total, completed + row["skipped_count"] + row["failed_count"])
        can_resume = (
            row["status"] in {"INTERRUPTED", "PARTIALLY_ROLLED_BACK", "FAILED"}
            and remaining > 0
        )
    else:
        completed = row["completed_count"]
        processed = row["completed_count"] + row["skipped_count"] + row["failed_count"]
        total = row["total_requested"]
        remaining = max(0, total - processed)
        can_resume = row["status"] in {"INTERRUPTED", "PARTIALLY_COMPLETED"} and remaining > 0

    return ExecutionJobStatusResponse(
        job_id=row["job_id"],
        job_type=row["job_type"],
        session_id=row["session_id"],
        folder_path=row["root_path"],
        status=row["status"],
        phase=row["phase"],
        phase_label=row["phase_label"],
        total_requested=total,
        processed_count=processed,
        remaining_count=remaining,
        completed_count=completed,
        skipped_count=row["skipped_count"],
        failed_count=row["failed_count"],
        items_per_second=0.0,
        elapsed_seconds=0.0,
        recent_errors=[],
        can_resume=can_resume,
        error=row.get("error_message"),
        result=None,
        rollback_result=None,
    )


def list_execution_jobs(
    limit: int = 20, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> List[ExecutionJobStatusResponse]:
    """Reconciles stale jobs and lists recent execution jobs (Phase 2B: `owner`'s only)."""
    reconcile_stale_sessions(active_job_session_ids=get_active_job_session_ids(), db_path=db_path, owner=owner)
    rows = list_execution_job_records(limit=limit, db_path=db_path, owner=owner)
    out: List[ExecutionJobStatusResponse] = []
    for r in rows:
        st = get_execution_job_status(r["job_id"], db_path=db_path, owner=owner)
        if st:
            out.append(st)
    return out
