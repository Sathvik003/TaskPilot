"""
Phase 2A — explicit claiming of legacy (pre-sign-in) local records.

Legacy records have `user_id IS NULL`. They are never claimed automatically (not at sign
in, refresh or startup). A signed-in desktop user can claim them explicitly:

- The caller shows the user the current counts (`legacy_summary`), and the claim must
  repeat exactly those counts (`expected`). If anything changed in between, nothing is
  claimed (ClaimConflict) and the user reviews again.
- The two SQLite files cannot be committed together atomically, so a claim is a short,
  journaled sequence of single-file transactions (each one is atomic and durable on
  its own):

    1. history DB:    record the claim intent (claim id + user id, status 'pending').
                      Nothing is claimed yet. At most one claim can be pending.
    2. conversion DB: claim its unowned rows and, in the same transaction, add the
                      counts to `legacy_claim_progress` for this claim id.
    3. history DB:    claim its unowned rows, write the audit row and mark the intent
                      'completed', all in one transaction.

  A crash or error between (or inside) the steps leaves a pending intent. While it is
  pending, only the SAME user can claim (which resumes and finishes it); every other
  account is refused (ClaimInProgress) and changes nothing. Every step re-checks, under
  the write lock, that the intent is still pending for this user, and each database is
  checked against the counts the user confirmed before it is changed.
- Only rows with `user_id IS NULL` change; records owned by anyone are never touched.
- Each completed claim writes exactly one audit row (`legacy_claim_events`), with the
  totals across any resumed attempts.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from .migrations import CONVERSION, HISTORY, ensure_ownership_schema

COUNT_KEYS = ("sessions", "execution_jobs", "conversion_jobs", "conversion_history")


class ClaimConflict(Exception):
    """The legacy records changed since the summary the user confirmed."""

    def __init__(self, current: Dict[str, int]) -> None:
        super().__init__("Local history changed since it was reviewed.")
        self.current = current


class ClaimInProgress(Exception):
    """Another account has an unfinished claim; only that account can complete it."""

    def __init__(self) -> None:
        super().__init__("Another account's claim of the local history is not finished.")


def _history_path(db_path: Optional[str]) -> str:
    from organizer.history import DEFAULT_DB_PATH

    return os.path.abspath(db_path or os.environ.get("TASKPILOT_DB_PATH") or DEFAULT_DB_PATH)


def _conversion_path(db_path: Optional[str]) -> str:
    from conversion.conversion_service import DEFAULT_CONVERSION_DB_PATH

    return os.path.abspath(db_path or os.environ.get("TASKPILOT_CONVERSION_DB_PATH") or DEFAULT_CONVERSION_DB_PATH)


def _prepare(history_db: str, conversion_db: str) -> sqlite3.Connection:
    """Makes sure both databases exist with the ownership schema, then returns a
    history connection with the conversion database attached as `conv`."""
    from conversion.conversion_service import _get_conv_db
    from organizer.history import get_db_connection, init_db

    init_db(history_db)
    _get_conv_db(conversion_db).close()  # creates/migrates the conversion database

    conn = get_db_connection(history_db)
    ensure_ownership_schema(conn, history_db, HISTORY)
    conn.isolation_level = None  # explicit transactions only
    conn.execute("ATTACH DATABASE ? AS conv", (conversion_db,))
    return conn


def _counts(conn: sqlite3.Connection) -> Dict[str, int]:
    def one(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    return {
        "sessions": one("SELECT COUNT(*) FROM main.organization_sessions WHERE user_id IS NULL"),
        "operation_records": one(
            "SELECT COUNT(*) FROM main.operation_records r "
            "JOIN main.organization_sessions s ON s.session_id = r.session_id WHERE s.user_id IS NULL"
        ),
        "execution_jobs": one("SELECT COUNT(*) FROM main.execution_jobs WHERE user_id IS NULL"),
        "conversion_jobs": one("SELECT COUNT(*) FROM conv.conversion_jobs WHERE user_id IS NULL"),
        "conversion_history": one("SELECT COUNT(*) FROM conv.conversion_history WHERE user_id IS NULL"),
    }


def legacy_summary(history_db: Optional[str] = None, conversion_db: Optional[str] = None) -> Dict[str, int]:
    """Counts of unclaimed (user_id IS NULL) local records. Read-only."""
    conn = _prepare(_history_path(history_db), _conversion_path(conversion_db))
    try:
        return _counts(conn)
    finally:
        conn.close()


def _pending_intent(conn: sqlite3.Connection) -> Optional[Tuple[str, str]]:
    row = conn.execute(
        "SELECT claim_id, user_id FROM main.legacy_claim_intents WHERE status = 'pending'"
    ).fetchone()
    return (row[0], row[1]) if row else None


def pending_claim_user(history_db: Optional[str] = None, conversion_db: Optional[str] = None) -> Optional[str]:
    """The user id of an unfinished (pending) claim, if any. Read-only."""
    conn = _prepare(_history_path(history_db), _conversion_path(conversion_db))
    try:
        pending = _pending_intent(conn)
        return pending[1] if pending else None
    finally:
        _close(conn)


def _close(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("DETACH DATABASE conv")
    except sqlite3.Error:
        pass
    conn.close()


def _mismatch(expected: Dict[str, int], current: Dict[str, int], keys: Tuple[str, ...]) -> bool:
    return any(int(expected.get(k, -1)) != current[k] for k in keys)


def _in_write_txn(conn: sqlite3.Connection, work):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work()
        if conn.in_transaction:
            conn.execute("COMMIT")
        return result
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _still_mine(conn: sqlite3.Connection, claim_id: str, user_id: str) -> bool:
    row = conn.execute(
        "SELECT user_id, status FROM main.legacy_claim_intents WHERE claim_id = ?", (claim_id,)
    ).fetchone()
    return bool(row) and row[0] == user_id and row[1] == "pending"


def _begin_or_resume(conn, user_id: str, expected: Dict[str, int], now_iso: str) -> Tuple[Optional[str], bool]:
    """Step 1 (history DB only). Returns (claim_id, resumed); claim_id None = nothing to claim."""

    def work():
        pending = _pending_intent(conn)
        if pending and pending[1] != user_id:
            raise ClaimInProgress()
        current = _counts(conn)
        if _mismatch(expected, current, COUNT_KEYS):
            raise ClaimConflict(current)
        if pending:
            return pending[0], True
        if not any(current[k] for k in COUNT_KEYS):
            return None, False
        claim_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO main.legacy_claim_intents (claim_id, user_id, status, created_at) VALUES (?, ?, 'pending', ?)",
            (claim_id, user_id, now_iso),
        )
        return claim_id, False

    return _in_write_txn(conn, work)


def _claim_conversion_step(conn, claim_id: str, user_id: str, expected: Dict[str, int], now_iso: str) -> bool:
    """Step 2 (writes the conversion DB only). Returns False if the claim is no longer
    pending for this user (finished meanwhile by another request of the same user)."""

    def work():
        if not _still_mine(conn, claim_id, user_id):
            return False
        current = _counts(conn)
        if _mismatch(expected, current, ("conversion_jobs", "conversion_history")):
            raise ClaimConflict(current)
        jobs = conn.execute(
            "UPDATE conv.conversion_jobs SET user_id = ? WHERE user_id IS NULL", (user_id,)
        ).rowcount
        hist = conn.execute(
            "UPDATE conv.conversion_history SET user_id = ? WHERE user_id IS NULL", (user_id,)
        ).rowcount
        conn.execute(
            "INSERT INTO conv.legacy_claim_progress (claim_id, user_id, conversion_jobs, conversion_history, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(claim_id) DO UPDATE SET "
            "conversion_jobs = conversion_jobs + excluded.conversion_jobs, "
            "conversion_history = conversion_history + excluded.conversion_history, "
            "updated_at = excluded.updated_at",
            (claim_id, user_id, jobs, hist, now_iso),
        )
        return True

    return _in_write_txn(conn, work)


def _claim_history_step(conn, claim_id: str, user_id: str, expected: Dict[str, int], now_iso: str):
    """Step 3 (writes the history DB only): claims, audits and completes the intent in
    one transaction. Returns the claimed totals, or None if the claim is no longer
    pending for this user."""

    def work():
        if not _still_mine(conn, claim_id, user_id):
            return None
        current = _counts(conn)
        if _mismatch(expected, current, ("sessions", "execution_jobs")):
            raise ClaimConflict(current)
        progress = conn.execute(
            "SELECT user_id, conversion_jobs, conversion_history FROM conv.legacy_claim_progress WHERE claim_id = ?",
            (claim_id,),
        ).fetchone()
        if not progress or progress[0] != user_id:
            # Step 2 must have committed for this claim; never complete without it.
            raise RuntimeError("legacy claim journal is inconsistent; nothing was completed")
        sessions = conn.execute(
            "UPDATE main.organization_sessions SET user_id = ? WHERE user_id IS NULL", (user_id,)
        ).rowcount
        jobs = conn.execute(
            "UPDATE main.execution_jobs SET user_id = ? WHERE user_id IS NULL", (user_id,)
        ).rowcount
        claimed = {
            "sessions": sessions,
            "operation_records": current["operation_records"],
            "execution_jobs": jobs,
            "conversion_jobs": int(progress[1]),
            "conversion_history": int(progress[2]),
        }
        conn.execute(
            "INSERT INTO main.legacy_claim_events (user_id, claimed_at, sessions, operation_records, "
            "execution_jobs, conversion_jobs, conversion_history) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, now_iso, *(claimed[k] for k in ("sessions", "operation_records", "execution_jobs",
                                                       "conversion_jobs", "conversion_history"))),
        )
        conn.execute(
            "UPDATE main.legacy_claim_intents SET status = 'completed', completed_at = ? WHERE claim_id = ?",
            (now_iso, claim_id),
        )
        return claimed

    return _in_write_txn(conn, work)


def claim_legacy_data(
    *,
    user_id: str,
    expected: Dict[str, int],
    history_db: Optional[str] = None,
    conversion_db: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, object]:
    """Assigns every unclaimed local record to `user_id` (journaled, resumable).

    Raises ClaimConflict (nothing more changed) when the unclaimed counts differ from
    `expected`, and ClaimInProgress (nothing changed) when another account has an
    unfinished claim. Returns {"claimed": counts, "already_claimed": bool, "resumed": bool}.
    Any other error leaves a pending claim that this same user can resume by retrying.
    """
    if not user_id or not isinstance(user_id, str):
        raise ValueError("A signed-in user is required to claim local history.")
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    zero = {"sessions": 0, "operation_records": 0, **{k: 0 for k in COUNT_KEYS}}
    conn = _prepare(_history_path(history_db), _conversion_path(conversion_db))
    try:
        claim_id, resumed = _begin_or_resume(conn, user_id, expected, now_iso)
        if claim_id is None:
            return {"claimed": zero, "already_claimed": True, "resumed": False}
        if not _claim_conversion_step(conn, claim_id, user_id, expected, now_iso):
            return {"claimed": zero, "already_claimed": True, "resumed": resumed}
        claimed = _claim_history_step(conn, claim_id, user_id, expected, now_iso)
        if claimed is None:
            return {"claimed": zero, "already_claimed": True, "resumed": resumed}
        return {"claimed": claimed, "already_claimed": False, "resumed": resumed}
    finally:
        _close(conn)
