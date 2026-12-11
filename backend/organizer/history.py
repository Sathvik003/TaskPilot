"""
TaskPilot File Organizer - Transaction History & Rollback Storage
-----------------------------------------------------------------
Persists organization, review, and execution job records using SQLite WAL mode.
Supports:
- Connection reuse for high-throughput incremental durability across tens of thousands of files.
- Background execution job persistence and duplicate-submission idempotency.
- Safe reconciliation of interrupted IN_PROGRESS sessions from durable operation records.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Set, Tuple

from local_data.authz import UNSCOPED, OwnerScope
from local_data.identity import current_local_user_id
from local_data.migrations import HISTORY, ensure_ownership_schema

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "taskpilot_history.db"
)

_SCHEMA_LOCK = threading.Lock()
_INITIALIZED_DBS: Set[str] = set()

# Phase 2A ownership: a new session/job row belongs to the signed-in desktop user of the
# request that creates it (None when signed out -> legacy/unclaimed). Pass `user_id`
# explicitly to override. Ownership is set on INSERT only: upserts and updates never
# change it, so a claimed or attributed record cannot be silently re-owned.
_FROM_REQUEST: Any = object()


def _owner(user_id: Any) -> Optional[str]:
    if user_id is _FROM_REQUEST:
        return current_local_user_id()
    return str(user_id) if user_id else None


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Idempotently creates required TaskPilot tables and indexes on an open connection."""
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS organization_sessions (
            session_id TEXT PRIMARY KEY,
            root_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL,
            total_requested INTEGER NOT NULL,
            completed_count INTEGER NOT NULL,
            skipped_count INTEGER NOT NULL,
            failed_count INTEGER NOT NULL,
            rolled_back_count INTEGER NOT NULL DEFAULT 0,
            summary_json TEXT
        );
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS operation_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            original_path TEXT NOT NULL,
            destination_path TEXT NOT NULL,
            operation_type TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL,
            sha256_hash TEXT,
            status TEXT NOT NULL,
            error_message TEXT,
            rolled_back INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (session_id) REFERENCES organization_sessions(session_id)
        );
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS execution_jobs (
            job_id TEXT PRIMARY KEY,
            job_type TEXT NOT NULL,
            request_fingerprint TEXT NOT NULL,
            session_id TEXT NOT NULL,
            root_path TEXT NOT NULL,
            status TEXT NOT NULL,
            phase TEXT NOT NULL,
            phase_label TEXT NOT NULL,
            total_requested INTEGER NOT NULL,
            completed_count INTEGER NOT NULL DEFAULT 0,
            skipped_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            payload_json TEXT,
            error_message TEXT
        );
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_operation_records_session_id ON operation_records(session_id);"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_execution_jobs_fingerprint ON execution_jobs(request_fingerprint);"
    )
    conn.commit()
    # Phase 2A: nullable user_id ownership (verified backup first when data exists).
    ensure_ownership_schema(conn, _connection_path(conn), HISTORY)


def _connection_path(conn: sqlite3.Connection) -> Optional[str]:
    row = conn.execute("PRAGMA database_list").fetchone()
    return (row[2] or None) if row else None


def get_db_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """
    Returns an open SQLite database connection with row factory enabled.
    Applies WAL journal mode and busy timeout, and guarantees schema initialization.
    """
    path = db_path or os.environ.get("TASKPILOT_DB_PATH") or DEFAULT_DB_PATH
    abs_path = os.path.abspath(path)
    db_key = os.path.normcase(abs_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    needs_schema = (not os.path.exists(abs_path)) or (os.path.getsize(abs_path) == 0) or (db_key not in _INITIALIZED_DBS)

    conn = sqlite3.connect(abs_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
    except Exception:
        pass
    if needs_schema:
        with _SCHEMA_LOCK:
            try:
                _ensure_schema(conn)
            except Exception:
                conn.close()  # never leak a handle (it would keep the file locked on Windows)
                raise
            _INITIALIZED_DBS.add(db_key)
    return conn


def init_db(db_path: Optional[str] = None) -> None:
    """Initializes database schema and indexes if they do not exist."""
    path = db_path or os.environ.get("TASKPILOT_DB_PATH") or DEFAULT_DB_PATH
    db_key = os.path.normcase(os.path.abspath(path))
    conn = get_db_connection(db_path)
    try:
        with _SCHEMA_LOCK:
            _ensure_schema(conn)
            _INITIALIZED_DBS.add(db_key)
    finally:
        conn.close()


def create_session(
    session_id: str,
    root_path: str,
    total_requested: int,
    status: str = "IN_PROGRESS",
    summary_json: Optional[str] = None,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
    user_id: Any = _FROM_REQUEST,
) -> None:
    """
    Persists an organization session with status IN_PROGRESS before any filesystem
    operations are performed, establishing durable upfront transaction tracking.
    """
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            """
            INSERT INTO organization_sessions (
                session_id, root_path, created_at, status,
                total_requested, completed_count, skipped_count, failed_count,
                rolled_back_count, summary_json, user_id
            ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                status = excluded.status,
                total_requested = excluded.total_requested;
            """,
            (
                session_id,
                root_path,
                now_iso,
                status,
                total_requested,
                summary_json or "{}",
                _owner(user_id),
            ),
        )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


def update_session_status(
    session_id: str,
    status: str,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    summary_json: Optional[str] = None,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    """Updates the session execution status and operation tallies."""
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    try:
        if summary_json is not None:
            conn.execute(
                """
                UPDATE organization_sessions
                SET status = ?, completed_count = ?, skipped_count = ?, failed_count = ?, summary_json = ?
                WHERE session_id = ?;
                """,
                (status, completed_count, skipped_count, failed_count, summary_json, session_id),
            )
        else:
            conn.execute(
                """
                UPDATE organization_sessions
                SET status = ?, completed_count = ?, skipped_count = ?, failed_count = ?
                WHERE session_id = ?;
                """,
                (status, completed_count, skipped_count, failed_count, session_id),
            )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


def save_session(
    session_id: str,
    root_path: str,
    status: str,
    total_requested: int,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    summary_json: Optional[str] = None,
    db_path: Optional[str] = None,
    user_id: Any = _FROM_REQUEST,
) -> None:
    """Inserts or updates an organization session idempotently."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO organization_sessions (
                session_id, root_path, created_at, status,
                total_requested, completed_count, skipped_count, failed_count,
                rolled_back_count, summary_json, user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                status = excluded.status,
                completed_count = excluded.completed_count,
                skipped_count = excluded.skipped_count,
                failed_count = excluded.failed_count,
                summary_json = excluded.summary_json;
            """,
            (
                session_id,
                root_path,
                now_iso,
                status,
                total_requested,
                completed_count,
                skipped_count,
                failed_count,
                summary_json or "{}",
                _owner(user_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def save_operation_record(
    record: Dict[str, Any],
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
    commit: bool = True,
) -> int:
    """
    Incrementally persists an individual operation record to SQLite immediately after its
    corresponding filesystem operation finishes. Reuses caller `conn` when supplied to avoid
    per-file connection open/PRAGMA/close overhead across tens of thousands of operations.
    """
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO operation_records (
                session_id, timestamp, original_path, destination_path,
                operation_type, file_size_bytes, sha256_hash, status,
                error_message, rolled_back
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                record["session_id"],
                record["timestamp"],
                record["original_path"],
                record["destination_path"],
                record["operation_type"],
                record.get("file_size_bytes", 0),
                record.get("sha256_hash"),
                record["status"],
                record.get("error_message"),
                record.get("rolled_back", 0),
            ),
        )
        if commit:
            conn.commit()
        return cursor.lastrowid
    finally:
        if own_conn:
            conn.close()


def save_operation_records(
    records: List[Dict[str, Any]],
    db_path: Optional[str] = None,
) -> None:
    """Batch inserts operation records for a session."""
    if not records:
        return
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        conn.executemany(
            """
            INSERT INTO operation_records (
                session_id, timestamp, original_path, destination_path,
                operation_type, file_size_bytes, sha256_hash, status,
                error_message, rolled_back
            ) VALUES (
                :session_id, :timestamp, :original_path, :destination_path,
                :operation_type, :file_size_bytes, :sha256_hash, :status,
                :error_message, :rolled_back
            );
            """,
            records,
        )
        conn.commit()
    finally:
        conn.close()


def get_sessions(
    limit: int = 20, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> List[Dict[str, Any]]:
    """Returns recent organization sessions ordered by creation date descending
    (Phase 2B: only `owner`'s sessions when the scope is enforced)."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    clause, params = owner.sql("user_id")
    try:
        rows = conn.execute(
            f"""
            SELECT session_id, root_path, created_at, status,
                   total_requested, completed_count, skipped_count,
                   failed_count, rolled_back_count, summary_json
            FROM organization_sessions
            WHERE 1 = 1{clause}
            ORDER BY created_at DESC
            LIMIT ?;
            """,
            (*params, limit),
        ).fetchall()
        result = []
        for r in rows:
            result.append(
                {
                    "session_id": r["session_id"],
                    "root_path": r["root_path"],
                    "created_at": r["created_at"],
                    "status": r["status"],
                    "total_requested": r["total_requested"],
                    "completed_count": r["completed_count"],
                    "skipped_count": r["skipped_count"],
                    "failed_count": r["failed_count"],
                    "rolled_back_count": r["rolled_back_count"],
                    "can_rollback": (r["completed_count"] > r["rolled_back_count"] and r["status"] != "ROLLED_BACK"),
                }
            )
        return result
    finally:
        conn.close()


def get_session_records(session_id: str, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieves all operation records associated with a session ID."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, session_id, timestamp, original_path, destination_path,
                   operation_type, file_size_bytes, sha256_hash, status,
                   error_message, rolled_back
            FROM operation_records
            WHERE session_id = ?
            ORDER BY id ASC;
            """,
            (session_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_session(session_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Retrieves a single session by its session_id."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT session_id, root_path, created_at, status,
                   total_requested, completed_count, skipped_count,
                   failed_count, rolled_back_count, summary_json
            FROM organization_sessions
            WHERE session_id = ?;
            """,
            (session_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_session_owner(session_id: str, db_path: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """(exists, owner user_id) of a session. Phase 2B authorization checks use this."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT user_id FROM organization_sessions WHERE session_id = ?;", (session_id,)
        ).fetchone()
        return (True, row["user_id"]) if row else (False, None)
    finally:
        conn.close()


def get_session_rollback_progress(
    session_id: str,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> Dict[str, int]:
    """
    Returns exact cumulative rollback progress directly from durable operation_records:
    - completed_unreverted: active COMPLETED records still eligible to restore
    - rolled_back_total: records already restored (rolled_back = 1 or status = 'ROLLED_BACK')
    - total_completed_eligible: total completed operations ever eligible for rollback
    """
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT status, rolled_back, COUNT(*) AS cnt
            FROM operation_records
            WHERE session_id = ?
            GROUP BY status, rolled_back;
            """,
            (session_id,),
        ).fetchall()
        completed_unreverted = 0
        rolled_back_total = 0
        for row in rows:
            st = row["status"]
            rb = row["rolled_back"]
            cnt = row["cnt"]
            if st == "COMPLETED" and not rb:
                completed_unreverted += cnt
            elif rb or st == "ROLLED_BACK":
                rolled_back_total += cnt
        return {
            "completed_unreverted": completed_unreverted,
            "rolled_back_total": rolled_back_total,
            "total_completed_eligible": completed_unreverted + rolled_back_total,
        }
    finally:
        if own_conn:
            conn.close()


def get_session_rolled_back_count(
    session_id: str,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> int:
    """Returns cumulative count of records already marked as rolled back for a session."""
    return get_session_rollback_progress(session_id, db_path=db_path, conn=conn)["rolled_back_total"]


def update_session_rollback_status(
    session_id: str,
    status: str,
    rolled_back_count: int,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    """Updates the session record after a rollback operation."""
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE organization_sessions
            SET status = ?, rolled_back_count = ?
            WHERE session_id = ?;
            """,
            (status, rolled_back_count, session_id),
        )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


def mark_record_rolled_back(
    record_id: int,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
    commit: bool = True,
) -> None:
    """Marks an individual operation record as rolled back."""
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE operation_records
            SET rolled_back = 1, status = 'ROLLED_BACK'
            WHERE id = ?;
            """,
            (record_id,),
        )
        if commit:
            conn.commit()
    finally:
        if own_conn:
            conn.close()


# --- Persistent Execution Jobs & Stale Session Reconciliation ---

def create_execution_job_record(
    job_data: Dict[str, Any],
    db_path: Optional[str] = None,
) -> None:
    """Persists a new background execution job entry in SQLite."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO execution_jobs (
                job_id, job_type, request_fingerprint, session_id, root_path,
                status, phase, phase_label, total_requested,
                completed_count, skipped_count, failed_count,
                created_at, updated_at, payload_json, error_message, user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                job_data["job_id"],
                job_data["job_type"],
                job_data["request_fingerprint"],
                job_data["session_id"],
                job_data["root_path"],
                job_data["status"],
                job_data["phase"],
                job_data["phase_label"],
                job_data["total_requested"],
                job_data.get("completed_count", 0),
                job_data.get("skipped_count", 0),
                job_data.get("failed_count", 0),
                now_iso,
                now_iso,
                job_data.get("payload_json"),
                job_data.get("error_message"),
                _owner(job_data.get("user_id", _FROM_REQUEST)),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def update_execution_job_record(
    job_id: str,
    status: str,
    phase: str,
    phase_label: str,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    error_message: Optional[str] = None,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    """Updates durable execution job progress/status in SQLite."""
    own_conn = conn is None
    if own_conn:
        init_db(db_path)
        conn = get_db_connection(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            """
            UPDATE execution_jobs
            SET status = ?, phase = ?, phase_label = ?,
                completed_count = ?, skipped_count = ?, failed_count = ?,
                updated_at = ?, error_message = ?
            WHERE job_id = ?;
            """,
            (
                status,
                phase,
                phase_label,
                completed_count,
                skipped_count,
                failed_count,
                now_iso,
                error_message,
                job_id,
            ),
        )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


def get_execution_job_record(job_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Fetches a single execution job record by job_id."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM execution_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_existing_job_by_fingerprint(
    request_fingerprint: str,
    db_path: Optional[str] = None,
    owner: OwnerScope = UNSCOPED,
) -> Optional[Dict[str, Any]]:
    """
    Looks up an existing active or un-reverted job sharing `request_fingerprint`
    so duplicate submissions cannot execute the same batch twice unless rolled back.
    Phase 2B: with an enforced scope only `owner`'s jobs are considered.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    clause, params = owner.sql("j.user_id")
    try:
        rows = conn.execute(
            f"""
            SELECT j.*, s.status AS session_status
            FROM execution_jobs j
            LEFT JOIN organization_sessions s ON j.session_id = s.session_id
            WHERE j.request_fingerprint = ?{clause}
            ORDER BY j.created_at DESC;
            """,
            (request_fingerprint, *params),
        ).fetchall()
        for row in rows:
            d = dict(row)
            if d["status"] == "RUNNING":
                return d
            if d["job_type"] != "ROLLBACK" and d["status"] == "COMPLETED" and d.get("session_status") != "ROLLED_BACK":
                return d
        return None
    finally:
        conn.close()


def list_execution_job_records(
    limit: int = 20, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> List[Dict[str, Any]]:
    """Lists recent execution jobs ordered by creation timestamp descending
    (Phase 2B: only `owner`'s jobs when the scope is enforced)."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    clause, params = owner.sql("user_id")
    try:
        rows = conn.execute(
            f"SELECT * FROM execution_jobs WHERE 1 = 1{clause} ORDER BY created_at DESC LIMIT ?;",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def reconcile_session_from_records(
    session_id: str,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Reconciles an interrupted IN_PROGRESS session header strictly from its durable
    operation_records without touching any files or losing history.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        sess_row = conn.execute(
            "SELECT * FROM organization_sessions WHERE session_id = ?;",
            (session_id,),
        ).fetchone()
        if not sess_row:
            return None
        sess = dict(sess_row)

        counts = conn.execute(
            """
            SELECT status, rolled_back, COUNT(*) AS cnt
            FROM operation_records
            WHERE session_id = ?
            GROUP BY status, rolled_back;
            """,
            (session_id,),
        ).fetchall()

        active_completed = 0
        rolled_back_total = 0
        skipped_total = 0
        failed_total = 0
        recorded_total = 0

        for c in counts:
            st = c["status"]
            rb = c["rolled_back"]
            n = c["cnt"]
            recorded_total += n
            if st == "COMPLETED" and not rb:
                active_completed += n
            elif st == "ROLLED_BACK" or rb:
                rolled_back_total += n
            elif st == "SKIPPED":
                skipped_total += n
            elif st == "FAILED":
                failed_total += n

        total_completed = active_completed + rolled_back_total
        total_requested = sess["total_requested"]
        unreached = max(0, total_requested - recorded_total)

        if active_completed == 0 and rolled_back_total > 0:
            reconciled_status = "ROLLED_BACK"
        elif active_completed > 0 and rolled_back_total > 0:
            reconciled_status = "PARTIALLY_ROLLED_BACK"
        elif total_completed > 0 and unreached == 0 and failed_total == 0:
            reconciled_status = "COMPLETED"
        elif total_completed > 0 or unreached > 0 or skipped_total > 0:
            reconciled_status = "PARTIALLY_COMPLETED"
        else:
            reconciled_status = "INTERRUPTED"

        try:
            meta = json.loads(sess.get("summary_json") or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}

        if unreached > 0:
            meta["interrupted"] = True
            meta["unreached_operations_count"] = unreached
        meta["reconciled_from_records"] = True
        meta["reconciled_at"] = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """
            UPDATE organization_sessions
            SET status = ?, completed_count = ?, skipped_count = ?, failed_count = ?,
                rolled_back_count = ?, summary_json = ?
            WHERE session_id = ?;
            """,
            (
                reconciled_status,
                total_completed,
                skipped_total,
                failed_total,
                rolled_back_total,
                json.dumps(meta),
                session_id,
            ),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM organization_sessions WHERE session_id = ?;", (session_id,)
        ).fetchone()
        return dict(updated) if updated else None
    finally:
        conn.close()


def reconcile_stale_sessions(
    active_job_session_ids: Optional[Set[str]] = None,
    db_path: Optional[str] = None,
    owner: OwnerScope = UNSCOPED,
) -> List[str]:
    """
    Reconciles stale IN_PROGRESS sessions and RUNNING execution_jobs whose workers
    are no longer running (e.g., after an OS restart). Never auto-resumes or auto-rolls back.
    Phase 2B: with an enforced scope only `owner`'s sessions and jobs are touched.
    """
    active_ids = active_job_session_ids or set()
    init_db(db_path)
    conn = get_db_connection(db_path)
    reconciled_ids: List[str] = []
    clause, params = owner.sql("user_id")
    try:
        stale_sessions = conn.execute(
            f"SELECT session_id FROM organization_sessions WHERE status = 'IN_PROGRESS'{clause};", params
        ).fetchall()
        stale_jobs = conn.execute(
            f"SELECT job_id, job_type, session_id FROM execution_jobs WHERE status = 'RUNNING'{clause};", params
        ).fetchall()
    finally:
        conn.close()

    for row in stale_sessions:
        sid = row["session_id"]
        if sid not in active_ids:
            res = reconcile_session_from_records(sid, db_path=db_path)
            if res:
                reconciled_ids.append(sid)

    for jrow in stale_jobs:
        if jrow["session_id"] not in active_ids:
            sid = jrow["session_id"]
            if jrow["job_type"] == "ROLLBACK":
                prog = get_session_rollback_progress(sid, db_path=db_path)
                remaining_rb = prog["completed_unreverted"]
                restored_rb = prog["rolled_back_total"]
                if remaining_rb > 0:
                    update_execution_job_record(
                        job_id=jrow["job_id"],
                        status="INTERRUPTED",
                        phase="interrupted",
                        phase_label=(
                            f"Rollback interrupted ({restored_rb:,} restored, {remaining_rb:,} remaining; "
                            f"safe to resume)."
                        ),
                        completed_count=restored_rb,
                        skipped_count=0,
                        failed_count=0,
                        error_message="Backend process stopped while rollback was in progress.",
                        db_path=db_path,
                    )
                else:
                    update_execution_job_record(
                        job_id=jrow["job_id"],
                        status="ROLLED_BACK",
                        phase="completed",
                        phase_label=f"Rollback completed ({restored_rb:,} restored).",
                        completed_count=restored_rb,
                        skipped_count=0,
                        failed_count=0,
                        error_message=None,
                        db_path=db_path,
                    )
            else:
                sess = get_session(sid, db_path=db_path)
                if sess:
                    update_execution_job_record(
                        job_id=jrow["job_id"],
                        status="INTERRUPTED" if sess["status"] in {"IN_PROGRESS", "PARTIALLY_COMPLETED", "INTERRUPTED"} else sess["status"],
                        phase="interrupted",
                        phase_label="Interrupted before completion (eligible for safe resume).",
                        completed_count=sess["completed_count"],
                        skipped_count=sess["skipped_count"],
                        failed_count=sess["failed_count"],
                        error_message="Backend process stopped while operation was in progress.",
                        db_path=db_path,
                    )

    return reconciled_ids
