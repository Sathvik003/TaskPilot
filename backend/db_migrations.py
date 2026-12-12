"""Controlled PostgreSQL schema migrations for the cloud deployment (Phase 4).

Three modes, chosen by TASKPILOT_DB_MIGRATIONS:

  auto      (default) the application applies its idempotent migrations when it starts,
            exactly as before. Desktop, local development and tests use this.
  external  the application never changes the schema. It checks that the required versions
            are recorded in schema_migrations and refuses to start otherwise. Migrations run
            once per deploy from this script (a paid Render preDeployCommand, or an operator):

                python db_migrations.py            apply pending migrations
                python db_migrations.py --check    list pending versions, change nothing
  startup   for a single free instance with no pre-deploy step (Render Free): the service
            applies pending migrations once while it starts, under the same advisory lock as
            this script and before it accepts traffic, then checks the schema like
            "external". If that fails the new version never becomes healthy and the previous
            one keeps serving. Migrations must stay additive (old code must keep working on
            the new schema), because the previous instance runs until the new one is live.

The advisory lock means overlapping runs (an old and a new instance, or the script and an
instance) apply each migration once. Session-level advisory locks need a direct connection:
a transaction-pooling endpoint (Neon "-pooler" host names) is refused. Output names migration
versions only: never the database URL or an error message that could contain connection
details.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from typing import List, Optional, Sequence

AUTH_VERSION = "001_initial_auth"
CLOUD_VERSION = "002_cloud_jobs"
REQUIRED_VERSIONS = (AUTH_VERSION, CLOUD_VERSION)  # in the order they must be applied

MODE_ENV = "TASKPILOT_DB_MIGRATIONS"
_MODES = ("auto", "external", "startup")
# Arbitrary fixed 64-bit key shared by every run of this script.
ADVISORY_LOCK_KEY = 0x7A5C_7061_6C6F_7401 & 0x7FFF_FFFF_FFFF_FFFF


def migrations_mode() -> str:
    mode = (os.getenv(MODE_ENV) or "auto").strip().lower()
    if mode not in _MODES:
        raise RuntimeError(f"{MODE_ENV} must be one of: {', '.join(_MODES)}.")
    return mode


def _is_postgres(database_url: Optional[str]) -> bool:
    return bool(database_url) and str(database_url).startswith(("postgresql://", "postgres://"))


def is_pooled_endpoint(database_url: Optional[str]) -> bool:
    """Neon's transaction-pooling (PgBouncer) host names contain "-pooler."."""
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(str(database_url or "")).hostname or "").lower()
    except ValueError:
        return False
    return "-pooler." in host


def applied_versions(database_url: str) -> List[str]:
    import psycopg
    from psycopg import errors

    with psycopg.connect(database_url, connect_timeout=15) as conn:
        try:
            rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        except errors.UndefinedTable:
            return []
    return [str(r[0]) for r in rows]


def pending_versions(database_url: str) -> List[str]:
    done = set(applied_versions(database_url))
    return [v for v in REQUIRED_VERSIONS if v not in done]


def require_applied(database_url: Optional[str], versions: Sequence[str]) -> None:
    """Used by the application in external mode: fail startup if the schema is behind."""
    if not _is_postgres(database_url):
        raise RuntimeError(f"{MODE_ENV}=external requires a PostgreSQL DATABASE_URL.")
    done = set(applied_versions(str(database_url)))
    missing = [v for v in versions if v not in done]
    if missing:
        raise RuntimeError(
            "Database schema is not up to date (pending: " + ", ".join(missing)
            + "). Run `python db_migrations.py` before starting the service, or use TASKPILOT_DB_MIGRATIONS=startup."
        )


_STARTUP_LOCK = threading.Lock()
_startup_done: set = set()


def prepare_schema(database_url: Optional[str], versions: Sequence[str]) -> bool:
    """Called by the application while it builds its repositories.

    Returns True when the schema is managed here (external / startup modes), so the caller
    must not run its own unlocked migrations; False in "auto" mode.
    """
    mode = migrations_mode()
    if mode == "auto":
        return False
    if mode == "startup":
        if not _is_postgres(database_url):
            raise RuntimeError(f"{MODE_ENV}=startup requires a PostgreSQL DATABASE_URL.")
        with _STARTUP_LOCK:
            if database_url not in _startup_done:
                apply_all(str(database_url))  # every pending migration, once per process
                _startup_done.add(str(database_url))
    require_applied(database_url, versions)
    return True


def apply_all(database_url: str, *, lock_timeout_seconds: float = 120.0) -> List[str]:
    """Applies every pending migration once, serialised by an advisory lock."""
    import psycopg

    from auth.db import PostgresAuthRepository
    from cloud.repository import CloudJobRepository

    if not _is_postgres(database_url):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL URL.")
    if is_pooled_endpoint(database_url):
        raise RuntimeError("Migrations need a direct database connection, not a pooled (-pooler) endpoint.")
    applied: List[str] = []
    with psycopg.connect(database_url, autocommit=True, connect_timeout=15) as lock_conn:
        deadline = time.monotonic() + lock_timeout_seconds
        while not lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_KEY,)).fetchone()[0]:
            if time.monotonic() >= deadline:
                raise TimeoutError("Another migration run is still holding the migration lock.")
            time.sleep(0.5)
        try:
            auth_repo = PostgresAuthRepository(database_url, min_size=1, max_size=1)
            try:
                applied += auth_repo.apply_migrations()
            finally:
                auth_repo.close()
            cloud_repo = CloudJobRepository(database_url=database_url)
            try:
                applied += cloud_repo.apply_migrations()
            finally:
                cloud_repo.close()
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    return applied


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Apply TaskPilot's PostgreSQL migrations.")
    parser.add_argument("--check", action="store_true", help="list pending migrations and change nothing")
    args = parser.parse_args(argv)

    from auth.config import load_auth_settings

    try:
        settings = load_auth_settings()
        # A deploy with an incomplete production configuration fails here, before any
        # schema change and before the new version receives traffic.
        settings.validate_for_startup()
    except (RuntimeError, ValueError) as exc:  # messages name settings, never their values
        print(f"migrations: configuration rejected: {exc}", file=sys.stderr)
        return 2
    if not _is_postgres(settings.database_url):
        print("migrations: DATABASE_URL must be a PostgreSQL URL.", file=sys.stderr)
        return 2

    try:
        if args.check:
            pending = pending_versions(settings.database_url)
            print("migrations: pending: " + (", ".join(pending) if pending else "none"))
            return 1 if pending else 0
        applied = apply_all(settings.database_url)
    except Exception as exc:  # connection errors can include host or user names: class only
        print(f"migrations: failed ({type(exc).__name__}); nothing further was applied.", file=sys.stderr)
        return 1
    print("migrations: applied: " + (", ".join(applied) if applied else "none (schema up to date)"))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
