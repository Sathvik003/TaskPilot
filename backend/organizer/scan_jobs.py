"""
TaskPilot File Organizer - Background Scan Job Manager
----------------------------------------------------
Executes read-only folder scans asynchronously in a background daemon thread
while tracking live traversal, hashing, and planning progress for responsive UI polling.
"""

import threading
import time
import uuid
from typing import Dict, Any, Optional

from local_data.authz import UNSCOPED, OwnerScope
from local_data.identity import current_local_user_id

from .scanner import validate_folder_path, scan_folder
from .schemas import ScanJobStartResponse, ScanJobStatusResponse

_JOBS_LOCK = threading.Lock()
_SCAN_JOBS: Dict[str, Dict[str, Any]] = {}
_MAX_RETAINED_JOBS = 10


def _prune_old_jobs_locked() -> None:
    """Retains only the most recent completed/failed jobs in memory."""
    if len(_SCAN_JOBS) <= _MAX_RETAINED_JOBS:
        return
    finished = [
        (jid, data["created_ts"])
        for jid, data in _SCAN_JOBS.items()
        if data["status"] != "RUNNING"
    ]
    finished.sort(key=lambda pair: pair[1])
    while len(_SCAN_JOBS) > _MAX_RETAINED_JOBS and finished:
        oldest_id, _ = finished.pop(0)
        _SCAN_JOBS.pop(oldest_id, None)


def start_scan_job(
    folder_path: str,
    include_subfolders: bool = True,
    detect_duplicates: bool = True,
    generate_plan: bool = True,
    recent_buffer_seconds: Optional[float] = None,
) -> ScanJobStartResponse:
    """
    Validates folder safety upfront, creates a tracked background scan job,
    and launches a daemon thread to execute `scan_folder` with live progress updates.
    """
    validated_path = validate_folder_path(folder_path)
    norm_path = str(validated_path)
    job_id = f"scan-{uuid.uuid4().hex[:10]}"
    now_mono = time.monotonic()

    with _JOBS_LOCK:
        _prune_old_jobs_locked()
        _SCAN_JOBS[job_id] = {
            "job_id": job_id,
            "user_id": current_local_user_id(),  # Phase 2B: owner, captured in the request thread
            "folder_path": norm_path,
            "status": "RUNNING",
            "phase": "initializing",
            "phase_label": "Starting background scan...",
            "files_discovered": 0,
            "folders_discovered": 0,
            "skipped_items": 0,
            "candidate_duplicate_files": 0,
            "hashed_files": 0,
            "duplicate_groups_found": 0,
            "started_mono": now_mono,
            "finished_elapsed": None,
            "created_ts": time.time(),
            "error": None,
            "result": None,
        }

    def _on_progress(update: Dict[str, Any]) -> None:
        with _JOBS_LOCK:
            job = _SCAN_JOBS.get(job_id)
            if not job or job["status"] != "RUNNING":
                return
            for key in (
                "phase",
                "phase_label",
                "files_discovered",
                "folders_discovered",
                "skipped_items",
                "candidate_duplicate_files",
                "hashed_files",
                "duplicate_groups_found",
            ):
                if key in update and update[key] is not None:
                    job[key] = update[key]

    def _worker() -> None:
        try:
            scan_res = scan_folder(
                folder_path=norm_path,
                include_subfolders=include_subfolders,
                detect_duplicates=detect_duplicates,
                generate_plan=generate_plan,
                recent_buffer_seconds=recent_buffer_seconds,
                progress_callback=_on_progress,
            )
            elapsed = round(time.monotonic() - now_mono, 3)
            with _JOBS_LOCK:
                job = _SCAN_JOBS.get(job_id)
                if job:
                    job["status"] = "COMPLETED"
                    job["phase"] = "completed"
                    job["phase_label"] = "Scan complete."
                    job["files_discovered"] = scan_res.summary.total_files
                    job["folders_discovered"] = scan_res.summary.total_folders
                    job["skipped_items"] = scan_res.skipped_items
                    if scan_res.duplicates:
                        job["duplicate_groups_found"] = scan_res.duplicates.total_duplicate_groups
                    job["finished_elapsed"] = elapsed
                    job["result"] = scan_res
        except Exception as exc:
            elapsed = round(time.monotonic() - now_mono, 3)
            with _JOBS_LOCK:
                job = _SCAN_JOBS.get(job_id)
                if job:
                    job["status"] = "FAILED"
                    job["phase"] = "failed"
                    job["phase_label"] = "Scan failed."
                    job["finished_elapsed"] = elapsed
                    job["error"] = str(exc)

    thread = threading.Thread(target=_worker, name=f"taskpilot-{job_id}", daemon=True)
    thread.start()

    return ScanJobStartResponse(
        job_id=job_id,
        folder_path=norm_path,
        status="RUNNING",
        message="Background folder scan started.",
    )


def get_scan_job_status(job_id: str, owner: OwnerScope = UNSCOPED) -> Optional[ScanJobStatusResponse]:
    """Returns a thread-safe live progress snapshot for `job_id`, or None if unknown
    (Phase 2B: also None when the job belongs to someone else)."""
    with _JOBS_LOCK:
        job = _SCAN_JOBS.get(job_id)
        if not job or not owner.allows(job.get("user_id")):
            return None
        elapsed = (
            job["finished_elapsed"]
            if job["finished_elapsed"] is not None
            else round(time.monotonic() - job["started_mono"], 2)
        )
        return ScanJobStatusResponse(
            job_id=job["job_id"],
            folder_path=job["folder_path"],
            status=job["status"],
            phase=job["phase"],
            phase_label=job["phase_label"],
            files_discovered=job["files_discovered"],
            folders_discovered=job["folders_discovered"],
            skipped_items=job["skipped_items"],
            candidate_duplicate_files=job["candidate_duplicate_files"],
            hashed_files=job["hashed_files"],
            duplicate_groups_found=job["duplicate_groups_found"],
            elapsed_seconds=elapsed,
            error=job["error"],
            result=job["result"],
        )
