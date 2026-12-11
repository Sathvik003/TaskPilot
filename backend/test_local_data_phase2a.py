"""
Phase 2A tests: local SQLite ownership migration (verified backup first), user
attribution of new records, the explicit legacy claim, and rollback regression.

Safety: every database lives in a TemporaryDirectory. The module defaults for the
history and conversion databases are redirected to temporary files as well, so even a
code path that falls back to a default can never reach the real databases. File
operations (rollback test) run only inside the temporary folder. The auth service is
in-memory with a mock email provider; real network calls are blocked.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import conversion.conversion_service as conv_mod  # noqa: E402
import main  # noqa: E402
import organizer.history as history_mod  # noqa: E402
from auth.crypto import EdDSAKeyManager  # noqa: E402
from auth.db import SQLiteAuthRepository  # noqa: E402
from auth.dependencies import set_auth_service_for_testing  # noqa: E402
from auth.email_service import MockEmailProvider  # noqa: E402
from auth.google_oidc import VerifiedGoogleClaims  # noqa: E402
from auth.service import AuthService  # noqa: E402
from local_data import migrations as mig  # noqa: E402
from local_data.identity import (  # noqa: E402
    ACCESS,
    OFFLINE_LEASE,
    LocalIdentity,
    LocalIdentityMiddleware,
    current_local_user_id,
    local_identity_override,
    resolve_credential,
)
from local_data import ownership as own  # noqa: E402
from local_data.ownership import ClaimConflict, ClaimInProgress, claim_legacy_data, legacy_summary  # noqa: E402
from organizer.auth import get_auth_token  # noqa: E402
from organizer.execution import execute_organization_plan  # noqa: E402
from organizer.rollback import rollback_session  # noqa: E402
from organizer.schemas import ApproveMoveItem, ExecuteRequest, RollbackRequest  # noqa: E402
from test_auth_phase1b import _FakeGoogleVerifier, _make_settings, _MutableClock  # noqa: E402

# The pre-Phase-2A schemas, exactly as the app created them before this phase.
OLD_HISTORY_DDL = """
CREATE TABLE organization_sessions (
    session_id TEXT PRIMARY KEY, root_path TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL, total_requested INTEGER NOT NULL, completed_count INTEGER NOT NULL,
    skipped_count INTEGER NOT NULL, failed_count INTEGER NOT NULL,
    rolled_back_count INTEGER NOT NULL DEFAULT 0, summary_json TEXT);
CREATE TABLE operation_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, timestamp TEXT NOT NULL,
    original_path TEXT NOT NULL, destination_path TEXT NOT NULL, operation_type TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL, sha256_hash TEXT, status TEXT NOT NULL, error_message TEXT,
    rolled_back INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (session_id) REFERENCES organization_sessions(session_id));
CREATE TABLE execution_jobs (
    job_id TEXT PRIMARY KEY, job_type TEXT NOT NULL, request_fingerprint TEXT NOT NULL,
    session_id TEXT NOT NULL, root_path TEXT NOT NULL, status TEXT NOT NULL, phase TEXT NOT NULL,
    phase_label TEXT NOT NULL, total_requested INTEGER NOT NULL,
    completed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    payload_json TEXT, error_message TEXT);
CREATE INDEX idx_operation_records_session_id ON operation_records(session_id);
CREATE INDEX idx_execution_jobs_fingerprint ON execution_jobs(request_fingerprint);
PRAGMA journal_mode=WAL;
"""

OLD_CONVERSION_DDL = """
CREATE TABLE conversion_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, original_filename TEXT NOT NULL,
    original_path TEXT NOT NULL, source_format TEXT NOT NULL, target_format TEXT NOT NULL,
    converted_at TEXT NOT NULL, status TEXT NOT NULL, output_path TEXT, output_dir TEXT,
    error_message TEXT);
CREATE TABLE conversion_jobs (
    job_id TEXT PRIMARY KEY, status TEXT NOT NULL, target_format TEXT NOT NULL,
    destination_dir TEXT NOT NULL, total_files INTEGER NOT NULL,
    completed_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0,
    cancelled_count INTEGER NOT NULL DEFAULT 0, progress_pct INTEGER NOT NULL DEFAULT 0,
    phase_label TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    items_json TEXT NOT NULL, error_message TEXT);
CREATE INDEX idx_conv_hist_date ON conversion_history(id DESC);
PRAGMA journal_mode=WAL;
"""

NOW = "2026-12-01T10:00:00+00:00"


def make_old_history(path: str, sessions: int = 3, records_per_session: int = 4, jobs: int = 2) -> None:
    c = sqlite3.connect(path)
    c.executescript(OLD_HISTORY_DDL)
    for i in range(sessions):
        sid = f"legacy-session-{i}"
        c.execute(
            "INSERT INTO organization_sessions VALUES (?, 'C:/legacy', ?, 'COMPLETED', ?, ?, 0, 0, 0, '{}')",
            (sid, NOW, records_per_session, records_per_session),
        )
        for j in range(records_per_session):
            c.execute(
                "INSERT INTO operation_records (session_id, timestamp, original_path, destination_path, "
                "operation_type, file_size_bytes, sha256_hash, status, error_message, rolled_back) "
                "VALUES (?, ?, ?, ?, 'ORGANIZE_MOVE', 10, NULL, 'COMPLETED', NULL, 0)",
                (sid, NOW, f"C:/legacy/f{i}_{j}.txt", f"C:/legacy/Docs/f{i}_{j}.txt"),
            )
    for k in range(jobs):
        c.execute(
            "INSERT INTO execution_jobs VALUES (?, 'NORMAL_ORGANIZATION', ?, ?, 'C:/legacy', 'COMPLETED', "
            "'completed', 'done', 1, 1, 0, 0, ?, ?, NULL, NULL)",
            (f"legacy-job-{k}", f"fp-{k}", f"legacy-session-{k % max(1, sessions)}", NOW, NOW),
        )
    c.commit()
    c.close()


def make_old_conversions(path: str, jobs: int = 2, history: int = 3) -> None:
    c = sqlite3.connect(path)
    c.executescript(OLD_CONVERSION_DDL)
    for k in range(jobs):
        c.execute(
            "INSERT INTO conversion_jobs VALUES (?, 'COMPLETED', 'PDF', 'C:/out', 1, 1, 0, 0, 100, 'done', ?, ?, '[]', NULL)",
            (f"legacy-conv-{k}", NOW, NOW),
        )
    for h in range(history):
        c.execute(
            "INSERT INTO conversion_history (job_id, original_filename, original_path, source_format, "
            "target_format, converted_at, status, output_path, output_dir, error_message) "
            "VALUES (?, 'a.txt', 'C:/a.txt', 'TXT', 'PDF', ?, 'COMPLETED', 'C:/out/a.pdf', 'C:/out', NULL)",
            (f"legacy-conv-{h % max(1, jobs)}", NOW),
        )
    c.commit()
    c.close()


def columns(path: str, table: str) -> list:
    c = sqlite3.connect(path)
    try:
        return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    finally:
        c.close()


def query(path: str, sql: str, params: tuple = ()) -> list:
    c = sqlite3.connect(path)
    try:
        return c.execute(sql, params).fetchall()
    finally:
        c.close()


class _TempDbMixin:
    """Temporary history/conversion databases; module defaults redirected to temp too."""

    def _setup_dbs(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="tp_p2a_")
        self.addCleanup(self.tmp.cleanup)
        self.base = os.path.realpath(self.tmp.name)
        self.history_db = os.path.join(self.base, "taskpilot_history.db")
        self.conv_db = os.path.join(self.base, "taskpilot_conversions.db")
        for target, value in (
            (history_mod, ("DEFAULT_DB_PATH", self.history_db)),
            (conv_mod, ("DEFAULT_CONVERSION_DB_PATH", self.conv_db)),
        ):
            p = patch.object(target, value[0], value[1])
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, {"TASKPILOT_DB_PATH": self.history_db})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(mig._forget_ready_state_for_testing)
        self.addCleanup(history_mod._INITIALIZED_DBS.clear)

    def backups(self) -> list:
        root = Path(self.base) / "taskpilot_backups"
        return sorted(p.name for p in root.iterdir()) if root.exists() else []


# ── 1. Migration ─────────────────────────────────────────────────────────────
class MigrationTests(_TempDbMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_dbs()

    def test_history_migration_backs_up_first_then_adds_nullable_columns(self) -> None:
        make_old_history(self.history_db, sessions=3, records_per_session=4, jobs=2)
        before = {t: query(self.history_db, f"SELECT * FROM {t} ORDER BY 1") for t in
                  ("organization_sessions", "operation_records", "execution_jobs")}

        history_mod.get_db_connection(self.history_db).close()

        self.assertIn("user_id", columns(self.history_db, "organization_sessions"))
        self.assertIn("user_id", columns(self.history_db, "execution_jobs"))
        self.assertNotIn("user_id", columns(self.history_db, "operation_records"))  # inherits via session
        # Existing data untouched; every legacy row stays unowned
        for table, rows in before.items():
            after = query(self.history_db, f"SELECT * FROM {table} ORDER BY 1")
            self.assertEqual(len(after), len(rows))
            self.assertEqual([r[: len(rows[0])] for r in after], rows)
        self.assertEqual(query(self.history_db, "SELECT COUNT(*) FROM organization_sessions WHERE user_id IS NOT NULL")[0][0], 0)
        self.assertEqual(query(self.history_db, "SELECT COUNT(*) FROM execution_jobs WHERE user_id IS NOT NULL")[0][0], 0)
        indexes = {r[0] for r in query(self.history_db, "SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertTrue({"idx_org_sessions_user_id", "idx_exec_jobs_user_id"} <= indexes)
        self.assertEqual(query(self.history_db, "PRAGMA integrity_check")[0][0], "ok")

        # A verified backup of the ORIGINAL (pre-migration) database was taken first
        [folder] = self.backups()
        self.assertTrue(folder.startswith("phase2a_history_premigration_"))
        fdir = Path(self.base) / "taskpilot_backups" / folder
        manifest = json.loads((fdir / "backup_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["integrity_check"], "ok")
        self.assertEqual(manifest["row_counts"], {"execution_jobs": 2, "operation_records": 12, "organization_sessions": 3})
        bfile = fdir / "taskpilot_history.db"
        self.assertEqual(hashlib.sha256(bfile.read_bytes()).hexdigest(), manifest["backup_sha256"])
        self.assertNotIn("user_id", columns(str(bfile), "organization_sessions"))
        self.assertEqual(query(str(bfile), "SELECT * FROM operation_records ORDER BY 1"), before["operation_records"])
        rec = query(self.history_db, "SELECT name, backup_path FROM local_schema_migrations")
        self.assertEqual(rec[0][0], mig.MIGRATION_NAME)
        self.assertTrue(rec[0][1].endswith("taskpilot_history.db"))

    def test_migration_is_idempotent_and_never_overwrites_a_backup(self) -> None:
        make_old_history(self.history_db)
        history_mod.get_db_connection(self.history_db).close()
        [first] = self.backups()
        first_file = Path(self.base) / "taskpilot_backups" / first / "taskpilot_history.db"
        first_hash = hashlib.sha256(first_file.read_bytes()).hexdigest()

        # A new process (caches cleared) runs the schema check again: no new backup
        mig._forget_ready_state_for_testing()
        history_mod._INITIALIZED_DBS.clear()
        history_mod.get_db_connection(self.history_db).close()
        self.assertEqual(self.backups(), [first])

        # Another old database in the same folder gets its own, new backup folder
        other = os.path.join(self.base, "other_history.db")
        make_old_history(other)
        history_mod.get_db_connection(other).close()
        self.assertEqual(len(self.backups()), 2)
        self.assertEqual(hashlib.sha256(first_file.read_bytes()).hexdigest(), first_hash)

    def test_new_empty_database_needs_no_backup(self) -> None:
        history_mod.init_db(self.history_db)
        conv_mod._get_conv_db(self.conv_db).close()
        self.assertIn("user_id", columns(self.history_db, "organization_sessions"))
        self.assertIn("user_id", columns(self.conv_db, "conversion_history"))
        self.assertEqual(self.backups(), [])

    def test_backup_failure_blocks_the_migration(self) -> None:
        make_old_history(self.history_db)
        with patch.object(mig, "_integrity", return_value="database disk image is malformed"):
            with self.assertRaises(mig.MigrationError):
                history_mod.get_db_connection(self.history_db)
        self.assertNotIn("user_id", columns(self.history_db, "organization_sessions"))
        self.assertEqual(query(self.history_db, "SELECT COUNT(*) FROM operation_records")[0][0], 12)

        with patch.object(mig, "create_verified_backup", side_effect=mig.MigrationError("disk full")):
            with self.assertRaises(mig.MigrationError):
                history_mod.get_db_connection(self.history_db)
        self.assertNotIn("user_id", columns(self.history_db, "organization_sessions"))

        history_mod.get_db_connection(self.history_db).close()  # works once the problem is gone
        self.assertIn("user_id", columns(self.history_db, "organization_sessions"))

    def test_post_migration_verification_failure_is_reported(self) -> None:
        make_old_history(self.history_db)
        real = mig.row_counts
        calls = {"n": 0}

        def flaky(conn, tables=None):
            calls["n"] += 1
            counts = real(conn, tables)
            if calls["n"] >= 3:  # 1: before, 2: backup copy, 3: after the migration -> pretend a row went missing
                counts = dict(counts, operation_records=counts["operation_records"] - 1)
            return counts

        with patch.object(mig, "row_counts", side_effect=flaky):
            with self.assertRaises(mig.MigrationError) as ctx:
                history_mod.get_db_connection(self.history_db)
        self.assertIn("verified backup", str(ctx.exception))
        self.assertEqual(len(self.backups()), 1)

    def test_conversion_migration_backs_up_and_keeps_rows(self) -> None:
        make_old_conversions(self.conv_db, jobs=2, history=3)
        conv_mod._get_conv_db(self.conv_db).close()
        self.assertIn("user_id", columns(self.conv_db, "conversion_jobs"))
        self.assertIn("user_id", columns(self.conv_db, "conversion_history"))
        self.assertEqual(query(self.conv_db, "SELECT COUNT(*) FROM conversion_history WHERE user_id IS NULL")[0][0], 3)
        [folder] = self.backups()
        self.assertTrue(folder.startswith("phase2a_conversion_premigration_"))
        self.assertIsNone(query(self.conv_db, "SELECT 1 FROM sqlite_master WHERE name='legacy_claim_events'") or None)


# ── 2. Attribution of new records ────────────────────────────────────────────
class AttributionTests(_TempDbMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_dbs()
        self.alice = LocalIdentity("user-alice", ACCESS)
        self.bob = LocalIdentity("user-bob", ACCESS)

    def owner(self, table: str, key: str, value: str, db: str | None = None) -> Any:
        rows = query(db or self.history_db, f"SELECT user_id FROM {table} WHERE {key} = ?", (value,))
        return rows[0][0] if rows else "<missing>"

    def test_sessions_and_jobs_belong_to_the_signed_in_user(self) -> None:
        with local_identity_override(self.alice):
            history_mod.create_session("s-alice", "C:/x", 1, db_path=self.history_db)
            history_mod.save_session("s-alice-2", "C:/x", "COMPLETED", 1, 1, 0, 0, db_path=self.history_db)
            history_mod.create_execution_job_record(
                {"job_id": "j-alice", "job_type": "NORMAL_ORGANIZATION", "request_fingerprint": "fp",
                 "session_id": "s-alice", "root_path": "C:/x", "status": "RUNNING", "phase": "p",
                 "phase_label": "l", "total_requested": 1},
                db_path=self.history_db,
            )
        history_mod.create_session("s-anon", "C:/x", 1, db_path=self.history_db)
        self.assertEqual(self.owner("organization_sessions", "session_id", "s-alice"), "user-alice")
        self.assertEqual(self.owner("organization_sessions", "session_id", "s-alice-2"), "user-alice")
        self.assertEqual(self.owner("execution_jobs", "job_id", "j-alice"), "user-alice")
        self.assertIsNone(self.owner("organization_sessions", "session_id", "s-anon"))

    def test_ownership_is_set_on_insert_only(self) -> None:
        with local_identity_override(self.alice):
            history_mod.create_session("s1", "C:/x", 1, db_path=self.history_db)
        with local_identity_override(self.bob):  # upserts by someone else never re-own
            history_mod.create_session("s1", "C:/x", 5, status="IN_PROGRESS", db_path=self.history_db)
            history_mod.save_session("s1", "C:/x", "COMPLETED", 5, 5, 0, 0, db_path=self.history_db)
            history_mod.update_session_status("s1", "COMPLETED", 5, 0, 0, db_path=self.history_db)
        history_mod.create_session("s1", "C:/x", 5, db_path=self.history_db)  # signed out: still Alice's
        self.assertEqual(self.owner("organization_sessions", "session_id", "s1"), "user-alice")
        # explicit override
        history_mod.create_session("s2", "C:/x", 1, db_path=self.history_db, user_id="user-explicit")
        self.assertEqual(self.owner("organization_sessions", "session_id", "s2"), "user-explicit")

    def test_conversion_jobs_and_history_inherit_the_owner(self) -> None:
        job = {"job_id": "cj-1", "status": "RUNNING", "target_format": "PDF", "destination_dir": "C:/o",
               "total_files": 1, "completed_count": 0, "failed_count": 0, "cancelled_count": 0,
               "progress_pct": 0, "phase_label": "x", "created_at": NOW, "updated_at": NOW, "items": [],
               "user_id": "user-alice"}
        conv_mod._upsert_job_record(job, db_path=self.conv_db)
        # Worker-thread snapshots (no request context) keep the owner
        conv_mod._upsert_job_record(dict(job, status="COMPLETED", user_id=None), db_path=self.conv_db)
        conv_mod._save_history_entry(job_id="cj-1", original_filename="a", original_path="a", source_format="TXT",
                                     target_format="PDF", status="FAILED", output_path=None, output_dir=None,
                                     error_message="x", db_path=self.conv_db)
        self.assertEqual(self.owner("conversion_jobs", "job_id", "cj-1", self.conv_db), "user-alice")
        self.assertEqual(self.owner("conversion_history", "job_id", "cj-1", self.conv_db), "user-alice")
        self.assertEqual(query(self.conv_db, "SELECT status FROM conversion_jobs")[0][0], "COMPLETED")

        anon = dict(job, job_id="cj-anon", user_id=None)
        conv_mod._upsert_job_record(anon, db_path=self.conv_db)
        self.assertIsNone(self.owner("conversion_jobs", "job_id", "cj-anon", self.conv_db))
        # A claim while the job is still running is not undone by the next progress write
        c = sqlite3.connect(self.conv_db)
        c.execute("UPDATE conversion_jobs SET user_id = 'user-bob' WHERE job_id = 'cj-anon'")
        c.commit()
        c.close()
        conv_mod._upsert_job_record(dict(anon, progress_pct=50), db_path=self.conv_db)
        self.assertEqual(self.owner("conversion_jobs", "job_id", "cj-anon", self.conv_db), "user-bob")

    def test_conversion_job_start_captures_the_request_user(self) -> None:
        src = os.path.join(self.base, "note.txt")
        Path(src).write_text("hello", encoding="utf-8")
        out = os.path.join(self.base, "converted")
        with patch.object(threading.Thread, "start", lambda self: None):  # do not run the worker
            with local_identity_override(self.alice):
                started = conv_mod.start_conversion_job(
                    file_paths=[src], target_format="PDF", destination_dir=out,
                    desktop_override=self.base, db_path=self.conv_db,
                )
        self.assertEqual(self.owner("conversion_jobs", "job_id", started.job_id, self.conv_db), "user-alice")
        with conv_mod._JOB_LOCK:
            conv_mod._CONVERSION_JOBS.pop(started.job_id, None)


# ── 3. Identity resolution & middleware ──────────────────────────────────────
class _AuthMixin:
    def _setup_auth(self) -> None:
        self.clock = _MutableClock(datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc))
        self.repo = SQLiteAuthRepository(":memory:")
        self.repo.apply_migrations()
        self.email = MockEmailProvider()
        self.settings = _make_settings()
        self.svc = AuthService(
            settings=self.settings, repo=self.repo, email_provider=self.email,
            key_manager=EdDSAKeyManager(self.settings),
            google_verifier=_FakeGoogleVerifier(VerifiedGoogleClaims(
                sub="g", email="g@example.com", email_normalized="g@example.com", email_verified=True,
                full_name="G", avatar_url=None)),
            now_fn=self.clock,
        )
        set_auth_service_for_testing(self.svc)
        self.addCleanup(set_auth_service_for_testing, None)
        self.addCleanup(self.repo.close)
        self.client = TestClient(main.app)
        self.blocked: list = []

        def _blocked(*a: Any, **k: Any) -> Any:
            self.blocked.append("network")
            raise requests.ConnectionError("blocked in tests")

        for target in ("auth.email_service.requests.post", "auth.email_service.smtplib.SMTP"):
            p = patch(target, side_effect=_blocked)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.assertEqual(self.blocked, []))

    def desktop_session(self, email: str) -> dict:
        self.client.post("/api/auth/register/start", json={
            "full_name": "User", "email": email, "accepted_terms": True, "accepted_privacy": True})
        otp = self.email.sent_messages[-1].otp_code
        resp = self.client.post("/api/auth/desktop/otp/verify", json={"email": email, "otp": otp, "purpose": "register"})
        self.assertEqual(resp.status_code, 200)
        return resp.json()


class IdentityTests(_AuthMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_auth()

    def test_access_token_lease_revocation_and_garbage(self) -> None:
        s = self.desktop_session("alice@example.com")
        uid = s["user"]["id"]
        self.assertEqual(resolve_credential(s["access_jwt"]), LocalIdentity(uid, ACCESS))
        self.assertEqual(resolve_credential(s["desktop_offline_lease"]), LocalIdentity(uid, OFFLINE_LEASE))
        for bad in ("", "garbage", "a.b.c", s["access_jwt"] + "x", "x" * 5000, s["refresh_token"]):
            self.assertIsNone(resolve_credential(bad))
        self.client.post("/api/auth/desktop/logout", json={"refresh_token": s["refresh_token"]})
        self.assertIsNone(resolve_credential(s["access_jwt"]))  # revoked session: no identity

    def test_middleware_propagates_identity_to_sync_endpoints_and_skips_auth_api(self) -> None:
        s = self.desktop_session("bob@example.com")
        app = FastAPI()
        app.add_middleware(LocalIdentityMiddleware)

        @app.get("/who")
        def who():  # sync endpoint: runs in the threadpool
            return {"user": current_local_user_id()}

        @app.get("/api/auth/who")
        def auth_who():
            return {"user": current_local_user_id()}

        c = TestClient(app)
        bearer = {"Authorization": f"Bearer {s['access_jwt']}"}
        self.assertEqual(c.get("/who", headers=bearer).json(), {"user": s["user"]["id"]})
        self.assertEqual(c.get("/who").json(), {"user": None})
        self.assertEqual(c.get("/who", headers={"Authorization": "Basic abc"}).json(), {"user": None})
        self.assertEqual(c.get("/api/auth/who", headers=bearer).json(), {"user": None})
        self.assertIsNone(current_local_user_id())  # nothing leaks outside a request

    def test_auth_routes_still_reject_an_offline_lease_as_bearer(self) -> None:
        s = self.desktop_session("carol@example.com")
        me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {s['desktop_offline_lease']}"})
        self.assertEqual(me.status_code, 401)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {s['access_jwt']}"}).status_code, 200
        )


# ── 4. Explicit legacy claim ─────────────────────────────────────────────────
class ClaimTests(_AuthMixin, _TempDbMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_dbs()
        self._setup_auth()
        make_old_history(self.history_db, sessions=3, records_per_session=4, jobs=2)
        make_old_conversions(self.conv_db, jobs=2, history=3)
        # One record already owned by someone else (e.g. created while they were signed in)
        history_mod.create_session("owned-by-other", "C:/x", 1, db_path=self.history_db, user_id="other-user")
        conv_mod._get_conv_db(self.conv_db).close()  # migrate the conversion DB too (no claim)
        self.token = {"X-TaskPilot-Token": get_auth_token()}

    def headers(self, bearer: str | None = None) -> dict:
        h = dict(self.token)
        if bearer:
            h["Authorization"] = f"Bearer {bearer}"
        return h

    EXPECTED = {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 2, "conversion_history": 3}

    def unowned(self) -> dict:
        return {
            "sessions": query(self.history_db, "SELECT COUNT(*) FROM organization_sessions WHERE user_id IS NULL")[0][0],
            "jobs": query(self.history_db, "SELECT COUNT(*) FROM execution_jobs WHERE user_id IS NULL")[0][0],
            "conv": query(self.conv_db, "SELECT COUNT(*) FROM conversion_jobs WHERE user_id IS NULL")[0][0],
            "hist": query(self.conv_db, "SELECT COUNT(*) FROM conversion_history WHERE user_id IS NULL")[0][0],
        }

    def test_summary_requires_local_token_and_a_signed_in_user(self) -> None:
        s = self.desktop_session("alice@example.com")
        self.assertEqual(self.client.get("/local-data/legacy", headers={"Authorization": f"Bearer {s['access_jwt']}"}).status_code, 401)
        self.assertEqual(self.client.get("/local-data/legacy", headers=self.headers()).status_code, 401)
        ok = self.client.get("/local-data/legacy", headers=self.headers(s["access_jwt"]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["unclaimed"], {"sessions": 3, "operation_records": 12, "execution_jobs": 2,
                                                  "conversion_jobs": 2, "conversion_history": 3})
        self.assertEqual((ok.json()["resume_pending"], ok.json()["claim_in_progress_elsewhere"]), (False, False))
        self.assertTrue(ok.json()["can_claim"])
        lease = self.client.get("/local-data/legacy", headers=self.headers(s["desktop_offline_lease"]))
        self.assertEqual(lease.status_code, 200)
        self.assertFalse(lease.json()["can_claim"])

    def test_signing_in_and_refreshing_never_claim_anything(self) -> None:
        before = self.unowned()
        s = self.desktop_session("alice@example.com")
        self.client.post("/api/auth/desktop/refresh", json={"refresh_token": s["refresh_token"]})
        self.client.get("/local-data/legacy", headers=self.headers(s["access_jwt"]))
        self.assertEqual(self.unowned(), before)
        self.assertEqual(query(self.history_db, "SELECT COUNT(*) FROM legacy_claim_events")[0][0], 0)

    def test_claim_is_explicit_restricted_and_idempotent(self) -> None:
        s = self.desktop_session("alice@example.com")
        uid = s["user"]["id"]
        url = "/local-data/legacy/claim"
        body = {"confirm": True, "expected": self.EXPECTED}

        self.assertEqual(self.client.post(url, json=body, headers=self.headers()).status_code, 401)
        self.assertEqual(self.client.post(url, json=body, headers=self.headers(s["desktop_offline_lease"])).status_code, 403)
        self.assertEqual(self.client.post(url, json=dict(body, confirm=False), headers=self.headers(s["access_jwt"])).status_code, 400)
        self.assertEqual(self.client.post(url, json={"confirm": True, "expected": {}}, headers=self.headers(s["access_jwt"])).status_code, 422)
        stale = self.client.post(url, json={"confirm": True, "expected": dict(self.EXPECTED, sessions=2)},
                                 headers=self.headers(s["access_jwt"]))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["detail"]["unclaimed"]["sessions"], 3)
        self.assertEqual(self.unowned(), {"sessions": 3, "jobs": 2, "conv": 2, "hist": 3})  # nothing changed

        ok = self.client.post(url, json=body, headers=self.headers(s["access_jwt"]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json(), {"claimed": {"sessions": 3, "operation_records": 12, "execution_jobs": 2,
                                                 "conversion_jobs": 2, "conversion_history": 3},
                                     "already_claimed": False, "resumed": False})
        self.assertEqual(self.unowned(), {"sessions": 0, "jobs": 0, "conv": 0, "hist": 0})
        owners = dict(query(self.history_db, "SELECT session_id, user_id FROM organization_sessions"))
        self.assertEqual(owners["owned-by-other"], "other-user")  # never touched
        self.assertEqual({v for k, v in owners.items() if k.startswith("legacy-")}, {uid})
        events = query(self.history_db, "SELECT user_id, sessions, operation_records, conversion_history FROM legacy_claim_events")
        self.assertEqual(events, [(uid, 3, 12, 3)])

        again = self.client.post(url, json={"confirm": True, "expected": {k: 0 for k in self.EXPECTED}},
                                 headers=self.headers(s["access_jwt"]))
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()["already_claimed"])
        self.assertEqual(self.client.post(url, json=body, headers=self.headers(s["access_jwt"])).status_code, 409)
        self.assertEqual(len(query(self.history_db, "SELECT * FROM legacy_claim_events")), 1)

        # A second account can no longer claim anything
        b = self.desktop_session("bob@example.com")
        summary = self.client.get("/local-data/legacy", headers=self.headers(b["access_jwt"])).json()
        self.assertFalse(summary["has_unclaimed"])

    def test_revoked_session_cannot_claim(self) -> None:
        s = self.desktop_session("alice@example.com")
        self.client.post("/api/auth/desktop/logout", json={"refresh_token": s["refresh_token"]})
        r = self.client.post("/local-data/legacy/claim", json={"confirm": True, "expected": self.EXPECTED},
                             headers=self.headers(s["access_jwt"]))
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.unowned()["sessions"], 3)

    def test_a_failing_step_rolls_back_that_database_only_and_claims_nothing_else(self) -> None:
        legacy_summary(self.history_db, self.conv_db)  # migrates both
        c = sqlite3.connect(self.conv_db)
        c.execute("CREATE TRIGGER fail_claim BEFORE UPDATE ON conversion_history BEGIN SELECT RAISE(ABORT, 'boom'); END;")
        c.commit()
        c.close()
        with self.assertRaises(sqlite3.Error):
            claim_legacy_data(user_id="user-x", expected=self.EXPECTED, history_db=self.history_db, conversion_db=self.conv_db)
        # The conversion_jobs update made earlier in the same step was rolled back too
        self.assertEqual(self.unowned(), {"sessions": 3, "jobs": 2, "conv": 2, "hist": 3})
        self.assertEqual(query(self.history_db, "SELECT COUNT(*) FROM legacy_claim_events")[0][0], 0)
        self.assertEqual(query(self.conv_db, "SELECT COUNT(*) FROM legacy_claim_progress")[0][0], 0)
        # ...and the unfinished claim is reserved for user-x
        self.assertEqual(query(self.history_db, "SELECT user_id, status FROM legacy_claim_intents"), [("user-x", "pending")])

    def test_concurrent_claims_have_exactly_one_winner(self) -> None:
        legacy_summary(self.history_db, self.conv_db)
        results: list = []
        barrier = threading.Barrier(2)

        def claim(user: str) -> None:
            barrier.wait()
            try:
                claim_legacy_data(user_id=user, expected=self.EXPECTED, history_db=self.history_db, conversion_db=self.conv_db)
                results.append(("ok", user))
            except (ClaimConflict, ClaimInProgress):
                results.append(("conflict", user))

        threads = [threading.Thread(target=claim, args=(u,)) for u in ("user-a", "user-b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(r[0] for r in results), ["conflict", "ok"])
        winner = next(u for k, u in results if k == "ok")
        owners = {r[0] for r in query(self.history_db, "SELECT DISTINCT user_id FROM organization_sessions WHERE session_id LIKE 'legacy-%'")}
        self.assertEqual(owners, {winner})
        self.assertEqual({r[0] for r in query(self.conv_db, "SELECT DISTINCT user_id FROM conversion_jobs")}, {winner})


# ── 4b. Recoverable claim across the two databases ───────────────────────────
class _SimulatedCrash(BaseException):
    """Stands in for the process dying: not an Exception, so nothing catches it as one."""


class ClaimRecoveryTests(_AuthMixin, _TempDbMixin, unittest.TestCase):
    EXPECTED = {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 2, "conversion_history": 3}
    URL = "/local-data/legacy/claim"

    def setUp(self) -> None:
        self._setup_dbs()
        self._setup_auth()
        make_old_history(self.history_db, sessions=3, records_per_session=4, jobs=2)
        make_old_conversions(self.conv_db, jobs=2, history=3)
        history_mod.create_session("owned-by-other", "C:/x", 1, db_path=self.history_db, user_id="other-user")
        legacy_summary(self.history_db, self.conv_db)  # migrates both (no claim)
        self.token = {"X-TaskPilot-Token": get_auth_token()}

    def headers(self, bearer: str) -> dict:
        return dict(self.token, Authorization=f"Bearer {bearer}")

    def claim(self, user: str, expected: dict | None = None) -> dict:
        return claim_legacy_data(user_id=user, expected=expected or self.EXPECTED,
                                 history_db=self.history_db, conversion_db=self.conv_db)

    def owners(self) -> dict:
        return {
            "sessions": sorted({str(r[0]) for r in query(self.history_db, "SELECT user_id FROM organization_sessions WHERE session_id LIKE 'legacy-%'")}),
            "jobs": sorted({str(r[0]) for r in query(self.history_db, "SELECT user_id FROM execution_jobs")}),
            "conv": sorted({str(r[0]) for r in query(self.conv_db, "SELECT user_id FROM conversion_jobs")}),
            "hist": sorted({str(r[0]) for r in query(self.conv_db, "SELECT user_id FROM conversion_history")}),
        }

    def crash_after_conversion_step(self, user: str) -> None:
        """Conversion DB committed, then the process dies before the history DB step."""
        with patch.object(own, "_claim_history_step", side_effect=_SimulatedCrash()):
            with self.assertRaises(_SimulatedCrash):
                self.claim(user)

    def events(self) -> list:
        return query(self.history_db, "SELECT user_id, sessions, operation_records, execution_jobs, "
                                      "conversion_jobs, conversion_history FROM legacy_claim_events")

    # The partially-claimed state
    def test_crash_between_the_two_databases_leaves_a_reserved_pending_claim(self) -> None:
        self.crash_after_conversion_step("user-a")
        self.assertEqual(self.owners(), {"sessions": ["None"], "jobs": ["None"], "conv": ["user-a"], "hist": ["user-a"]})
        self.assertEqual(query(self.history_db, "SELECT user_id, status FROM legacy_claim_intents"), [("user-a", "pending")])
        self.assertEqual(query(self.conv_db, "SELECT user_id, conversion_jobs, conversion_history FROM legacy_claim_progress"),
                         [("user-a", 2, 3)])
        self.assertEqual(self.events(), [])  # audit is written only when the claim completes

    def test_same_user_resumes_and_completes_with_one_audit_row(self) -> None:
        self.crash_after_conversion_step("user-a")
        # The user re-reviews: only the history part is still unowned
        remaining = {k: v for k, v in legacy_summary(self.history_db, self.conv_db).items() if k != "operation_records"}
        self.assertEqual(remaining, {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0})
        result = self.claim("user-a", remaining)
        self.assertEqual(result, {"claimed": {"sessions": 3, "operation_records": 12, "execution_jobs": 2,
                                              "conversion_jobs": 2, "conversion_history": 3},
                                  "already_claimed": False, "resumed": True})
        self.assertEqual(self.owners(), {"sessions": ["user-a"], "jobs": ["user-a"], "conv": ["user-a"], "hist": ["user-a"]})
        self.assertEqual(self.events(), [("user-a", 3, 12, 2, 2, 3)])
        self.assertEqual(query(self.history_db, "SELECT status FROM legacy_claim_intents"), [("completed",)])
        # Idempotent afterwards: nothing more is claimed or audited
        again = self.claim("user-a", {k: 0 for k in self.EXPECTED})
        self.assertTrue(again["already_claimed"])
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(query(self.history_db, "SELECT user_id FROM organization_sessions WHERE session_id = 'owned-by-other'"),
                         [("other-user",)])

    def test_another_user_cannot_claim_the_rest_or_take_over(self) -> None:
        self.crash_after_conversion_step("user-a")
        before = self.owners()
        remaining = {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0}
        for expected in (remaining, self.EXPECTED, {k: 0 for k in self.EXPECTED}):
            with self.assertRaises(ClaimInProgress):
                self.claim("user-b", expected)
        self.assertEqual(self.owners(), before)  # nothing moved, nothing re-owned
        self.assertEqual(query(self.history_db, "SELECT user_id, status FROM legacy_claim_intents"), [("user-a", "pending")])
        self.assertEqual(self.events(), [])
        # user-a can still finish; user-b then has nothing to claim
        self.claim("user-a", remaining)
        self.assertEqual(self.owners(), {"sessions": ["user-a"], "jobs": ["user-a"], "conv": ["user-a"], "hist": ["user-a"]})
        self.assertTrue(self.claim("user-b", {k: 0 for k in self.EXPECTED})["already_claimed"])
        self.assertEqual([e[0] for e in self.events()], ["user-a"])

    def test_crash_before_anything_is_claimed_still_reserves_the_claim(self) -> None:
        with patch.object(own, "_claim_conversion_step", side_effect=_SimulatedCrash()):
            with self.assertRaises(_SimulatedCrash):
                self.claim("user-a")
        self.assertEqual(self.owners(), {"sessions": ["None"], "jobs": ["None"], "conv": ["None"], "hist": ["None"]})
        with self.assertRaises(ClaimInProgress):
            self.claim("user-b")
        self.assertEqual(self.owners()["conv"], ["None"])
        self.assertFalse(self.claim("user-a")["already_claimed"])
        self.assertEqual(self.events(), [("user-a", 3, 12, 2, 2, 3)])

    def test_history_step_failure_then_retry(self) -> None:
        c = sqlite3.connect(self.history_db)
        c.execute("CREATE TRIGGER fail_hist BEFORE UPDATE OF user_id ON execution_jobs BEGIN SELECT RAISE(ABORT, 'boom'); END;")
        c.commit()
        c.close()
        with self.assertRaises(sqlite3.Error):
            self.claim("user-a")
        # Conversion part committed; the history step rolled back as a whole (sessions too)
        self.assertEqual(self.owners(), {"sessions": ["None"], "jobs": ["None"], "conv": ["user-a"], "hist": ["user-a"]})
        c = sqlite3.connect(self.history_db)
        c.execute("DROP TRIGGER fail_hist")
        c.commit()
        c.close()
        remaining = {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0}
        self.assertTrue(self.claim("user-a", remaining)["resumed"])
        self.assertEqual(self.events(), [("user-a", 3, 12, 2, 2, 3)])

    def test_resume_when_only_the_conversion_database_had_legacy_rows(self) -> None:
        # Nothing unowned in the history DB: after the crash every count is zero, but the
        # claim is still pending and must be completed (and audited), not reported as done.
        c = sqlite3.connect(self.history_db)
        c.execute("UPDATE organization_sessions SET user_id = 'earlier' WHERE user_id IS NULL")
        c.execute("UPDATE execution_jobs SET user_id = 'earlier' WHERE user_id IS NULL")
        c.commit()
        c.close()
        expected = {"sessions": 0, "execution_jobs": 0, "conversion_jobs": 2, "conversion_history": 3}
        with patch.object(own, "_claim_history_step", side_effect=_SimulatedCrash()):
            with self.assertRaises(_SimulatedCrash):
                self.claim("user-a", expected)
        result = self.claim("user-a", {k: 0 for k in self.EXPECTED})
        self.assertEqual((result["already_claimed"], result["resumed"]), (False, True))
        self.assertEqual(self.events(), [("user-a", 0, 0, 0, 2, 3)])
        self.assertEqual(query(self.history_db, "SELECT status FROM legacy_claim_intents"), [("completed",)])

    def test_resume_still_checks_the_counts_the_user_confirmed(self) -> None:
        self.crash_after_conversion_step("user-a")
        history_mod.create_session("signed-out-later", "C:/y", 1, db_path=self.history_db, user_id=None)
        with self.assertRaises(ClaimConflict):
            self.claim("user-a", {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0})
        self.assertEqual(self.owners()["sessions"], ["None"])
        self.claim("user-a", {"sessions": 4, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0})
        self.assertEqual(self.owners()["sessions"], ["user-a"])

    def test_only_one_pending_claim_can_exist(self) -> None:
        c = sqlite3.connect(self.history_db)
        try:
            c.execute("INSERT INTO legacy_claim_intents VALUES ('c1', 'u1', 'pending', 't', NULL)")
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("INSERT INTO legacy_claim_intents VALUES ('c2', 'u2', 'pending', 't', NULL)")
        finally:
            c.rollback()
            c.close()

    def test_api_reports_the_pending_claim_without_revealing_the_other_user(self) -> None:
        a = self.desktop_session("alice@example.com")
        b = self.desktop_session("bob@example.com")
        self.crash_after_conversion_step(a["user"]["id"])

        mine = self.client.get("/local-data/legacy", headers=self.headers(a["access_jwt"])).json()
        self.assertEqual((mine["has_unclaimed"], mine["can_claim"], mine["resume_pending"], mine["claim_in_progress_elsewhere"]),
                         (True, True, True, False))
        theirs_resp = self.client.get("/local-data/legacy", headers=self.headers(b["access_jwt"]))
        theirs = theirs_resp.json()
        self.assertEqual((theirs["can_claim"], theirs["resume_pending"], theirs["claim_in_progress_elsewhere"]), (False, False, True))
        self.assertNotIn(a["user"]["id"], theirs_resp.text)

        body = {"confirm": True, "expected": {"sessions": 3, "execution_jobs": 2, "conversion_jobs": 0, "conversion_history": 0}}
        refused = self.client.post(self.URL, json=body, headers=self.headers(b["access_jwt"]))
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["detail"]["code"], "claim_in_progress")
        self.assertNotIn(a["user"]["id"], refused.text)
        self.assertEqual(self.owners()["sessions"], ["None"])

        done = self.client.post(self.URL, json=body, headers=self.headers(a["access_jwt"]))
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["resumed"], True)
        self.assertEqual(done.json()["claimed"]["conversion_jobs"], 2)
        after = self.client.get("/local-data/legacy", headers=self.headers(b["access_jwt"])).json()
        self.assertEqual((after["has_unclaimed"], after["claim_in_progress_elsewhere"]), (False, False))


# ── 5. Rollback regression with ownership ────────────────────────────────────
class RollbackOwnershipTests(_TempDbMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_dbs()
        self.root = os.path.join(self.base, "downloads_sim")
        os.makedirs(self.root)

    def _execute(self, name: str) -> tuple:
        p = os.path.join(self.root, f"{name}.pdf")
        Path(p).write_bytes(f"%PDF-1.4 {name}".encode())
        res = execute_organization_plan(
            ExecuteRequest(folder_path=self.root, approved_moves=[
                ApproveMoveItem(original_path=p, category="PDFs", expected_size_bytes=os.path.getsize(p))]),
            db_path=self.history_db, recent_buffer_seconds=0.0,
        )
        self.assertEqual(res.status, "COMPLETED")
        return res.session_id, p

    def test_owned_and_claimed_sessions_roll_back_normally(self) -> None:
        with local_identity_override(LocalIdentity("user-alice", ACCESS)):
            owned_sid, owned_path = self._execute("owned")
        legacy_sid, legacy_path = self._execute("legacy")
        self.assertEqual(query(self.history_db, "SELECT user_id FROM organization_sessions WHERE session_id=?", (owned_sid,))[0][0], "user-alice")
        self.assertIsNone(query(self.history_db, "SELECT user_id FROM organization_sessions WHERE session_id=?", (legacy_sid,))[0][0])

        expected = legacy_summary(self.history_db, self.conv_db)
        claim_legacy_data(user_id="user-bob", expected=expected, history_db=self.history_db, conversion_db=self.conv_db)

        for sid, path in ((owned_sid, owned_path), (legacy_sid, legacy_path)):
            self.assertFalse(os.path.exists(path))
            r = rollback_session(RollbackRequest(session_id=sid), db_path=self.history_db)
            self.assertEqual(r.status, "ROLLED_BACK")
            self.assertTrue(os.path.exists(path))
        owners = dict(query(self.history_db, "SELECT session_id, user_id FROM organization_sessions"))
        self.assertEqual(owners[owned_sid], "user-alice")  # rollback never changes ownership
        self.assertEqual(owners[legacy_sid], "user-bob")


if __name__ == "__main__":
    unittest.main()
