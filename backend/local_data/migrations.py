"""
Phase 2A — additive ownership migration for the local SQLite databases.

Adds a nullable `user_id TEXT` column (plus indexes) to the user-owned tables:

    taskpilot_history.db      organization_sessions, execution_jobs
    taskpilot_conversions.db  conversion_jobs, conversion_history

`operation_records` is not altered: each record belongs to its organization session
and inherits ownership through `session_id` (no rewrite of its 65k+ rows).

Safety rules, in order:
1. If a database that already holds data needs the migration, a verified backup is
   taken first with the SQLite online-backup API into a NEW folder (never reused or
   overwritten). The backup must pass `PRAGMA integrity_check` and have exactly the
   same row count in every table as the source; a manifest is written next to it.
   If any of this fails, the migration is NOT applied and an error is raised.
2. The migration runs in a single `BEGIN IMMEDIATE` transaction, re-checking the
   schema inside it (another process may have migrated meanwhile). It only adds
   columns, indexes and bookkeeping tables; it never drops, rewrites or deletes data.
3. Afterwards the database must pass `integrity_check` and every table must still
   have its original row count, otherwise an error is raised (the backup is intact).

Existing rows keep `user_id = NULL` (legacy, unclaimed). Nothing is ever claimed here.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

MIGRATION_NAME = "phase2a_user_ownership_v1"

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_BACKUP_ROOT = BACKEND_DIR / "backups"
_DEFAULT_DB_DIRS = {
    os.path.normcase(str(BACKEND_DIR / "organizer")),
    os.path.normcase(str(BACKEND_DIR / "conversion")),
}

HISTORY = "history"
CONVERSION = "conversion"

OWNERSHIP_TABLES: Dict[str, Tuple[str, ...]] = {
    HISTORY: ("organization_sessions", "execution_jobs"),
    CONVERSION: ("conversion_jobs", "conversion_history"),
}

OWNERSHIP_INDEXES: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    HISTORY: (
        ("idx_org_sessions_user_id", "organization_sessions", "user_id, created_at DESC"),
        ("idx_exec_jobs_user_id", "execution_jobs", "user_id, created_at DESC"),
    ),
    CONVERSION: (
        ("idx_conv_jobs_user_id", "conversion_jobs", "user_id, created_at DESC"),
        ("idx_conv_hist_user_id", "conversion_history", "user_id, id DESC"),
    ),
}

_BOOKKEEPING_SQL = """
CREATE TABLE IF NOT EXISTS local_schema_migrations (
    name TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL,
    backup_path TEXT,
    row_counts_json TEXT NOT NULL
)
"""

# Audit trail of explicit legacy claims (history database only).
LEGACY_CLAIM_EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS legacy_claim_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    sessions INTEGER NOT NULL,
    operation_records INTEGER NOT NULL,
    execution_jobs INTEGER NOT NULL,
    conversion_jobs INTEGER NOT NULL,
    conversion_history INTEGER NOT NULL
)
"""

# Recoverable cross-database claims. A claim touches two SQLite files, which cannot be
# committed together atomically. The history database therefore holds a claim journal:
# the intent (with the claiming user's id) is committed BEFORE either database changes,
# and at most one claim can be pending at a time (partial unique index). The conversion
# database records, in the same transaction as its own updates, how much it claimed for
# that claim id. See local_data/ownership.py.
LEGACY_CLAIM_INTENTS_SQL = (
    """
CREATE TABLE IF NOT EXISTS legacy_claim_intents (
    claim_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'completed')),
    created_at TEXT NOT NULL,
    completed_at TEXT
)
""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_legacy_claim_one_pending "
    "ON legacy_claim_intents(status) WHERE status = 'pending'",
)

LEGACY_CLAIM_PROGRESS_SQL = (
    """
CREATE TABLE IF NOT EXISTS legacy_claim_progress (
    claim_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    conversion_jobs INTEGER NOT NULL DEFAULT 0,
    conversion_history INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
""",
)

# Bookkeeping tables each database kind must have (created idempotently).
_BOOKKEEPING_TABLES: Dict[str, Tuple[str, ...]] = {
    HISTORY: ("local_schema_migrations", "legacy_claim_events", "legacy_claim_intents"),
    CONVERSION: ("local_schema_migrations", "legacy_claim_progress"),
}

_READY: set = set()
_READY_LOCK = threading.Lock()


class MigrationError(RuntimeError):
    """The ownership migration (or its mandatory pre-migration backup) did not succeed."""


# ── helpers ──────────────────────────────────────────────────────────────────
def _is_memory(db_path: Optional[str]) -> bool:
    return not db_path or db_path == ":memory:" or str(db_path).startswith("file::memory:")


def _db_key(db_path: Optional[str]) -> str:
    return ":memory:" if _is_memory(db_path) else os.path.normcase(os.path.abspath(str(db_path)))


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


def _user_tables(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def row_counts(conn: sqlite3.Connection, tables: Optional[Iterable[str]] = None) -> Dict[str, int]:
    names = list(tables) if tables is not None else _user_tables(conn)
    return {t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in names}


def _integrity(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    return "ok" if len(rows) == 1 and rows[0][0] == "ok" else "; ".join(str(r[0]) for r in rows[:5])


def missing_ownership_tables(conn: sqlite3.Connection, kind: str) -> List[str]:
    existing = set(_user_tables(conn))
    return [t for t in OWNERSHIP_TABLES[kind] if t in existing and "user_id" not in _columns(conn, t)]


def backup_root_for(db_path: str) -> Path:
    """backend/backups for the app's own databases; otherwise a `taskpilot_backups`
    folder next to the database (tests and custom locations)."""
    override = (os.environ.get("TASKPILOT_LOCAL_BACKUP_DIR") or "").strip()
    if override:
        return Path(override)
    parent = os.path.normcase(os.path.dirname(os.path.abspath(db_path)))
    if parent in _DEFAULT_DB_DIRS:
        return DEFAULT_BACKUP_ROOT
    return Path(os.path.dirname(os.path.abspath(db_path))) / "taskpilot_backups"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ── backup ───────────────────────────────────────────────────────────────────
def create_verified_backup(conn: sqlite3.Connection, db_path: str, kind: str, counts: Dict[str, int]) -> Path:
    """Copies the live database with the SQLite backup API into a brand-new folder and
    verifies the copy. Returns the backup file path. Raises MigrationError on any failure.
    Existing backups are never touched: the folder name is unique and created exclusively."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = backup_root_for(db_path) / f"phase2a_{kind}_premigration_{stamp}_{secrets.token_hex(3)}"
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.mkdir(exist_ok=False)
        target = folder / os.path.basename(db_path)
        dst = sqlite3.connect(str(target))
        try:
            conn.backup(dst)
            # A self-contained single file (no -wal/-shm needed to read or restore it)
            dst.execute("PRAGMA journal_mode=DELETE")
        finally:
            dst.close()

        check = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True)
        try:
            integrity = _integrity(check)
            copied = row_counts(check, counts.keys())
        finally:
            check.close()
        if integrity != "ok":
            raise MigrationError(f"backup integrity check failed: {integrity}")
        if copied != counts:
            raise MigrationError("backup row counts differ from the live database")

        manifest = {
            "purpose": "Automatic verified backup taken immediately before the Phase 2A ownership migration.",
            "migration": MIGRATION_NAME,
            "database": kind,
            "source_path": os.path.abspath(db_path),
            "backup_file": target.name,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "integrity_check": integrity,
            "row_counts": counts,
            "backup_sha256": _sha256(target),
            "sqlite_version": sqlite3.sqlite_version,
            "restore": "Stop TaskPilot, then copy this file over the source path (keep the current file aside first).",
        }
        with open(folder / "backup_manifest.json", "x", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2)
        return target
    except MigrationError:
        raise
    except Exception as exc:  # disk full, permissions, locked database...
        raise MigrationError(f"pre-migration backup failed ({exc.__class__.__name__}: {exc})") from None


# ── migration ────────────────────────────────────────────────────────────────
def _ensure_indexes(conn: sqlite3.Connection, kind: str) -> None:
    existing = set(_user_tables(conn))
    for name, table, cols in OWNERSHIP_INDEXES[kind]:
        if table in existing and "user_id" in _columns(conn, table):
            conn.execute(f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}"({cols})')


def ensure_ownership_schema(conn: sqlite3.Connection, db_path: Optional[str], kind: str) -> Optional[Path]:
    """Idempotently brings `conn` to the Phase 2A ownership schema.

    Call after the base tables exist. Returns the backup path when a backup was taken.
    Raises MigrationError if the backup or the post-migration verification fails; in
    that case the database is left exactly as it was (or the backup holds the original).
    """
    if kind not in OWNERSHIP_TABLES:
        raise ValueError(f"unknown database kind {kind!r}")
    key = (_db_key(db_path), kind)
    with _READY_LOCK:
        if key in _READY and not _is_memory(db_path):
            return None

    if conn.in_transaction:
        conn.commit()
    missing = missing_ownership_tables(conn, kind)
    present = set(_user_tables(conn))
    needs_bookkeeping = any(t not in present for t in _BOOKKEEPING_TABLES[kind])
    backup_path: Optional[Path] = None

    if missing or needs_bookkeeping:
        before = row_counts(conn)
        if missing and any(before.values()) and not _is_memory(db_path):
            backup_path = create_verified_backup(conn, str(db_path), kind, before)

        previous_isolation = conn.isolation_level
        conn.isolation_level = None  # explicit transaction control below
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table in missing_ownership_tables(conn, kind):  # re-check under the write lock
                    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN user_id TEXT NULL')
                _ensure_indexes(conn, kind)
                conn.execute(_BOOKKEEPING_SQL)
                if kind == HISTORY:
                    conn.execute(LEGACY_CLAIM_EVENTS_SQL)
                    for sql in LEGACY_CLAIM_INTENTS_SQL:
                        conn.execute(sql)
                else:
                    for sql in LEGACY_CLAIM_PROGRESS_SQL:
                        conn.execute(sql)
                conn.execute(
                    "INSERT OR IGNORE INTO local_schema_migrations (name, applied_at, backup_path, row_counts_json) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        MIGRATION_NAME,
                        datetime.now(timezone.utc).isoformat(),
                        str(backup_path) if backup_path else None,
                        json.dumps(before, sort_keys=True),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        except sqlite3.Error as exc:
            raise MigrationError(f"ownership migration failed and was rolled back ({exc})") from None
        finally:
            conn.isolation_level = previous_isolation

        if missing:
            after = row_counts(conn, before.keys())
            integrity = _integrity(conn)
            if integrity != "ok" or after != before:
                where = f" The verified backup is at {backup_path}." if backup_path else ""
                raise MigrationError(
                    f"post-migration verification failed (integrity: {integrity}; row counts "
                    f"{'unchanged' if after == before else 'changed'}).{where}"
                )
    else:
        _ensure_indexes(conn, kind)
        if conn.in_transaction:
            conn.commit()

    with _READY_LOCK:
        if not _is_memory(db_path):
            _READY.add(key)
    return backup_path


def _forget_ready_state_for_testing() -> None:
    with _READY_LOCK:
        _READY.clear()
