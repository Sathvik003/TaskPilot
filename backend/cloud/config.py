"""Phase 3 cloud processing settings (environment, read once per process)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return max(minimum, int(raw)) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class CloudSettings:
    storage_root: Path            # every job folder lives below this
    job_ttl_seconds: int          # uploads and outputs are deleted after this
    sweep_interval_seconds: int   # how often expired jobs are purged
    max_file_bytes: int           # per uploaded file (Phase 1B: 100 MB)
    max_batch_bytes: int          # per job (Phase 1B: 250 MB)
    max_files_per_job: int
    max_active_jobs_per_user: int  # jobs still holding files
    sqlite_path: Optional[str]    # development job store when DATABASE_URL is unset
    database_url: Optional[str]
    # Phase 4 bounds: all users' stored uploads + outputs, and one user's uploads per 24 h
    max_storage_bytes: int = 8 * 1024 ** 3
    daily_upload_bytes_per_user: int = 2 * 1024 ** 3
    # Analyses, ZIP exports and conversions running at the same time across all users;
    # later jobs wait their turn. 1 on a 512 MB instance (one LibreOffice at a time).
    max_concurrent_jobs: int = 2


def load_cloud_settings(*, max_file_bytes: int, max_batch_bytes: int, database_url: Optional[str],
                        auth_sqlite_path: Optional[str]) -> CloudSettings:
    root = (os.getenv("TASKPILOT_CLOUD_STORAGE_DIR") or "").strip()
    storage_root = Path(root) if root else Path(tempfile.gettempdir()) / "taskpilot_cloud_jobs"
    sqlite_path = (os.getenv("TASKPILOT_CLOUD_SQLITE_PATH") or "").strip() or None
    if not sqlite_path and not database_url:
        if auth_sqlite_path and auth_sqlite_path != ":memory:":
            sqlite_path = str(Path(auth_sqlite_path).with_name("taskpilot_cloud_jobs.db"))
        else:
            sqlite_path = ":memory:"
    return CloudSettings(
        storage_root=storage_root,
        job_ttl_seconds=_int_env("TASKPILOT_CLOUD_JOB_TTL_SECONDS", 2 * 3600, minimum=60),
        sweep_interval_seconds=_int_env("TASKPILOT_CLOUD_SWEEP_SECONDS", 600, minimum=5),
        max_file_bytes=max_file_bytes,
        max_batch_bytes=max_batch_bytes,
        max_files_per_job=_int_env("TASKPILOT_CLOUD_MAX_FILES_PER_JOB", 1000),
        max_active_jobs_per_user=_int_env("TASKPILOT_CLOUD_MAX_ACTIVE_JOBS", 5),
        sqlite_path=sqlite_path,
        database_url=database_url,
        max_storage_bytes=_int_env("TASKPILOT_CLOUD_MAX_STORAGE_BYTES", 8 * 1024 ** 3),
        daily_upload_bytes_per_user=_int_env("TASKPILOT_CLOUD_DAILY_UPLOAD_BYTES", 2 * 1024 ** 3),
        max_concurrent_jobs=_int_env("TASKPILOT_CLOUD_MAX_CONCURRENT_JOBS", 2),
    )
