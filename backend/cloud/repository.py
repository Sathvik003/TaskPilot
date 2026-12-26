"""
Phase 3 — cloud job store (PostgreSQL in cloud mode, SQLite for development/tests).

Ownership is enforced in SQL: every read or write that names a job or file also names
the owner (`AND user_id = ?`). A job or file of another user is indistinguishable from
one that does not exist. Only the expiry sweeper lists jobs across users, and it only
ever receives ids to purge.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_VERSION = "002_cloud_jobs"

_JOB_COLUMNS = (
    "job_id", "user_id", "kind", "status", "phase_label", "progress_pct", "file_count", "total_bytes",
    "params_json", "result_json", "error_message", "expires_at", "purged_at", "created_at", "updated_at",
)
_FILE_COLUMNS = (
    "file_id", "job_id", "user_id", "role", "display_name", "rel_path", "storage_key", "size_bytes",
    "sha256", "created_at",
)
_UPDATABLE = {"status", "phase_label", "progress_pct", "file_count", "total_bytes", "params_json",
              "result_json", "error_message", "expires_at", "purged_at"}

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS cloud_jobs (
    job_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('organizer', 'converter')),
    status TEXT NOT NULL, phase_label TEXT NOT NULL DEFAULT '', progress_pct INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0, total_bytes INTEGER NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL DEFAULT '{}', result_json TEXT NOT NULL DEFAULT '{}', error_message TEXT,
    expires_at TEXT NOT NULL, purged_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_cloud_jobs_user ON cloud_jobs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_cloud_jobs_expiry ON cloud_jobs(expires_at);
CREATE TABLE IF NOT EXISTS cloud_files (
    file_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES cloud_jobs(job_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('input', 'output')),
    display_name TEXT NOT NULL, rel_path TEXT NOT NULL, storage_key TEXT NOT NULL,
    size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (job_id, role, rel_path));
CREATE INDEX IF NOT EXISTS idx_cloud_files_job ON cloud_files(job_id, role);
"""


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _as_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _normalize(row: Optional[Dict[str, Any]], columns: Sequence[str]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    out: Dict[str, Any] = {}
    for col in columns:
        val = row[col]
        if col.endswith("_id") and val is not None:
            val = str(val)
        elif col.endswith("_at"):
            val = _as_dt(val)
        out[col] = val
    if "params_json" in out:
        out["params"] = json.loads(out.pop("params_json") or "{}")
        out["result"] = json.loads(out.pop("result_json") or "{}")
    return out


class CloudJobRepository:
    """One implementation for both engines; only placeholders and connections differ."""

    def __init__(self, *, sqlite_path: Optional[str] = None, database_url: Optional[str] = None) -> None:
        if bool(sqlite_path) == bool(database_url):
            raise ValueError("Exactly one of sqlite_path or database_url is required.")
        self._lock = threading.RLock()
        self._pool = None
        self._sqlite: Optional[sqlite3.Connection] = None
        if database_url:
            from psycopg_pool import ConnectionPool
            from psycopg.rows import dict_row

            from auth.db import pool_sizes

            min_size, max_size = pool_sizes()
            self._pool = ConnectionPool(database_url, min_size=min_size, max_size=max_size,
                                        kwargs={"row_factory": dict_row}, open=True)
            self.dialect = "postgres"
        else:
            if sqlite_path != ":memory:":
                Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            self._sqlite = sqlite3.connect(sqlite_path, check_same_thread=False, isolation_level=None)
            self._sqlite.row_factory = sqlite3.Row
            self._sqlite.execute("PRAGMA foreign_keys = ON")
            if sqlite_path != ":memory:":
                self._sqlite.execute("PRAGMA journal_mode = WAL")
            self.dialect = "sqlite"

    # ── plumbing ──
    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
        if self._sqlite is not None:
            self._sqlite.close()

    def _sql(self, text: str) -> str:
        return text.replace("?", "%s") if self.dialect == "postgres" else text

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        if self._pool is not None:
            with self._pool.connection() as conn:
                with conn.transaction():
                    yield conn
            return
        with self._lock:
            conn = self._sqlite
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _one(self, sql: str, params: Tuple[Any, ...]) -> Optional[Dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute(self._sql(sql), params).fetchone()
            return dict(row) if row is not None else None

    def _all(self, sql: str, params: Tuple[Any, ...]) -> List[Dict[str, Any]]:
        with self._tx() as conn:
            return [dict(r) for r in conn.execute(self._sql(sql), params).fetchall()]

    def _exec(self, sql: str, params: Tuple[Any, ...]) -> int:
        with self._tx() as conn:
            cur = conn.execute(self._sql(sql), params)
            return int(cur.rowcount or 0)

    def _ts(self, dt: datetime) -> Any:
        return dt if self.dialect == "postgres" else _iso(dt)

    # ── schema ──
    def apply_migrations(self) -> List[str]:
        if self.dialect == "sqlite":
            with self._lock:
                self._sqlite.executescript(_SQLITE_DDL)
            return []
        applied: List[str] = []
        sql_text = (MIGRATIONS_DIR / "002_cloud_jobs.sql").read_text(encoding="utf-8")
        with self._tx() as conn:
            conn.execute(sql_text)
            if not conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (MIGRATION_VERSION,)).fetchone():
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (MIGRATION_VERSION,))
                applied.append(MIGRATION_VERSION)
        return applied

    def run_rollback_002_for_testing(self) -> None:
        if self.dialect != "postgres":
            raise RuntimeError("rollback SQL is for disposable PostgreSQL test databases")
        with self._tx() as conn:
            conn.execute((MIGRATIONS_DIR / "002_rollback_cloud_jobs.sql").read_text(encoding="utf-8"))

    # ── jobs ──
    def create_job(self, *, job_id: str, user_id: str, kind: str, status: str, phase_label: str,
                   params: Dict[str, Any], expires_at: datetime, now: datetime) -> Dict[str, Any]:
        self._exec(
            "INSERT INTO cloud_jobs (job_id, user_id, kind, status, phase_label, params_json, result_json, "
            "expires_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, '{}', ?, ?, ?)",
            (job_id, user_id, kind, status, phase_label, json.dumps(params), self._ts(expires_at), self._ts(now), self._ts(now)),
        )
        return self.get_job(job_id=job_id, user_id=user_id)

    def get_job(self, *, job_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        row = self._one("SELECT * FROM cloud_jobs WHERE job_id = ? AND user_id = ?", (job_id, user_id))
        return _normalize(row, _JOB_COLUMNS)

    def list_jobs(self, *, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._all("SELECT * FROM cloud_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                         (user_id, max(1, min(int(limit), 200))))
        return [_normalize(r, _JOB_COLUMNS) for r in rows]

    def count_active_jobs(self, *, user_id: str) -> int:
        """Jobs still in progress (uploading, analyzing, awaiting review, exporting,
        converting). Finished jobs keep their files until they expire (and stay bounded by
        the storage and daily upload quotas) but no longer block new work."""
        row = self._one("SELECT COUNT(*) AS n FROM cloud_jobs WHERE user_id = ? AND purged_at IS NULL "
                        "AND status NOT IN ('COMPLETED', 'PARTIAL', 'FAILED')", (user_id,))
        return int(row["n"]) if row else 0

    def update_job(self, *, job_id: str, user_id: str, now: datetime, expect_status: Optional[Sequence[str]] = None,
                   **fields: Any) -> bool:
        """Updates an owned job. With `expect_status`, only when the job is in one of those
        states (atomic state transitions). Returns whether a row changed."""
        sets, params = ["updated_at = ?"], [self._ts(now)]
        for key, value in fields.items():
            if key not in _UPDATABLE:
                raise ValueError(f"not updatable: {key}")
            if key in ("params_json", "result_json") and not isinstance(value, str):
                value = json.dumps(value)
            if key in ("expires_at", "purged_at") and isinstance(value, datetime):
                value = self._ts(value)
            sets.append(f"{key} = ?")
            params.append(value)
        where, wparams = "job_id = ? AND user_id = ?", [job_id, user_id]
        if expect_status:
            where += " AND status IN (" + ", ".join("?" for _ in expect_status) + ")"
            wparams.extend(expect_status)
        return self._exec(f"UPDATE cloud_jobs SET {', '.join(sets)} WHERE {where}", (*params, *wparams)) > 0

    # ── files ──
    def add_file(self, *, file_id: str, job_id: str, user_id: str, role: str, display_name: str, rel_path: str,
                 storage_key: str, size_bytes: int, sha256: str, now: datetime) -> Dict[str, Any]:
        self._exec(
            "INSERT INTO cloud_files (file_id, job_id, user_id, role, display_name, rel_path, storage_key, size_bytes, "
            "sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (file_id, job_id, user_id, role, display_name, rel_path, storage_key, int(size_bytes), sha256, self._ts(now)),
        )
        return self.get_file(file_id=file_id, job_id=job_id, user_id=user_id)

    def get_file(self, *, file_id: str, job_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        row = self._one("SELECT * FROM cloud_files WHERE file_id = ? AND job_id = ? AND user_id = ?",
                        (file_id, job_id, user_id))
        return _normalize(row, _FILE_COLUMNS)

    def list_files(self, *, job_id: str, user_id: str, role: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM cloud_files WHERE job_id = ? AND user_id = ?"
        params: Tuple[Any, ...] = (job_id, user_id)
        if role:
            sql += " AND role = ?"
            params += (role,)
        return [_normalize(r, _FILE_COLUMNS) for r in self._all(sql + " ORDER BY created_at, rel_path", params)]

    def input_totals(self, *, job_id: str, user_id: str) -> Tuple[int, int]:
        row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes), 0) AS b FROM cloud_files "
                        "WHERE job_id = ? AND user_id = ? AND role = 'input'", (job_id, user_id))
        return (int(row["n"]), int(row["b"])) if row else (0, 0)

    def rel_path_taken(self, *, job_id: str, user_id: str, role: str, rel_path: str) -> bool:
        return self._one("SELECT 1 AS x FROM cloud_files WHERE job_id = ? AND user_id = ? AND role = ? AND rel_path = ?",
                         (job_id, user_id, role, rel_path)) is not None

    def delete_files(self, *, job_id: str, user_id: str, role: Optional[str] = None,
                     rel_path: Optional[str] = None) -> int:
        sql = "DELETE FROM cloud_files WHERE job_id = ? AND user_id = ?"
        params: Tuple[Any, ...] = (job_id, user_id)
        if role:
            sql += " AND role = ?"
            params += (role,)
        if rel_path is not None:
            sql += " AND rel_path = ?"
            params += (rel_path,)
        return self._exec(sql, params)

    # ── quotas (Phase 4) ──
    def user_upload_bytes_since(self, *, user_id: str, since: datetime) -> int:
        """Bytes this user uploaded into jobs created since `since` (kept after files expire)."""
        row = self._one("SELECT COALESCE(SUM(total_bytes), 0) AS b FROM cloud_jobs WHERE user_id = ? AND created_at >= ?",
                        (user_id, self._ts(since)))
        return int(row["b"]) if row else 0

    def stored_bytes(self) -> int:
        """Bytes of all files currently held for every user (records go when files are purged)."""
        row = self._one("SELECT COALESCE(SUM(size_bytes), 0) AS b FROM cloud_files", ())
        return int(row["b"]) if row else 0

    # ── expiry sweep (system, across users) ──
    def expired_jobs(self, *, now: datetime, limit: int = 500) -> List[Tuple[str, str]]:
        rows = self._all("SELECT job_id, user_id FROM cloud_jobs WHERE purged_at IS NULL AND expires_at <= ? "
                         "ORDER BY expires_at LIMIT ?", (self._ts(now), limit))
        return [(str(r["job_id"]), str(r["user_id"])) for r in rows]

    def live_job_keys(self) -> List[Tuple[str, str]]:
        rows = self._all("SELECT job_id, user_id FROM cloud_jobs WHERE purged_at IS NULL", ())
        return [(str(r["job_id"]), str(r["user_id"])) for r in rows]
