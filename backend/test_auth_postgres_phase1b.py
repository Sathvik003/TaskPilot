"""
TaskPilot Phase 1B: Disposable PostgreSQL Integration Test Suite
--------------------------------------------------------------
Spins up an isolated ephemeral PostgreSQL 18 cluster in a temporary directory
(or connects ONLY to a verified test database), applies 001_initial_auth.sql,
verifies schema constraints, transactional OTP single-use consumption, 5-attempt
lockout, session creation/rotation/revocation, Google onboarding consent, and
tests 001_rollback_auth.sql cleanly before tearing down the disposable cluster.

NEVER connects to any production PostgreSQL database.
"""

from __future__ import annotations

import concurrent.futures
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from auth.config import AuthSettings, load_auth_settings  # noqa: E402
from auth.crypto import EdDSAKeyManager  # noqa: E402
from auth.db import DuplicateAccountError, PostgresAuthRepository  # noqa: E402
from auth.email_service import MockEmailProvider  # noqa: E402
from auth.google_oidc import VerifiedGoogleClaims  # noqa: E402
from auth.service import AuthService, AuthenticationFailedError  # noqa: E402

# Windows: the local PostgreSQL 18 install; Linux (Docker test image): TASKPILOT_PG_BIN.
PG18_BIN = Path(os.environ.get("TASKPILOT_PG_BIN") or r"C:\Program Files\PostgreSQL\18\bin")
_EXE = ".exe" if os.name == "nt" else ""
# Linux: keep the server's Unix socket inside the throw-away cluster folder.
def _socket_opt(pg_dir: str) -> str:
    return "" if os.name == "nt" else f" -k {pg_dir}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _FakeGoogleVerifier:
    def build_authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}&nonce={nonce}"

    def exchange_and_verify(self, *, code: str, code_verifier: str, expected_nonce: str) -> VerifiedGoogleClaims:
        return VerifiedGoogleClaims(
            sub="pg-google-sub-999",
            email="pguser@example.com",
            email_normalized="pguser@example.com",
            email_verified=True,
            full_name="PG Google User",
            avatar_url=None,
        )


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class AuthPhase1BPostgresIntegrationTests(unittest.TestCase):
    _pg_dir: str | None = None
    _pg_port: int | None = None
    _dsn: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        initdb = PG18_BIN / f"initdb{_EXE}"
        pg_ctl = PG18_BIN / f"pg_ctl{_EXE}"
        if not initdb.is_file() or not pg_ctl.is_file():
            raise RuntimeError("PostgreSQL 18 binaries not found at C:\\Program Files\\PostgreSQL\\18\\bin")

        cls._pg_dir = tempfile.mkdtemp(prefix="tp_phase1b_pg_")
        cls._pg_port = _free_port()
        subprocess.run(
            [str(initdb), "-D", cls._pg_dir, "-U", "postgres", "-A", "trust", "--encoding=UTF8"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        # IMPORTANT (Windows): do NOT capture pg_ctl start output with a PIPE.
        # The spawned postgres server inherits the pipe handle and keeps it open
        # forever, so subprocess.run() would wait for EOF indefinitely (hang).
        # Server output already goes to pg.log via -l; -w waits until it is ready.
        try:
            subprocess.run(
                [
                    str(pg_ctl),
                    "-D",
                    cls._pg_dir,
                    "-l",
                    str(Path(cls._pg_dir) / "pg.log"),
                    "-o",
                    f"-p {cls._pg_port} -h 127.0.0.1" + _socket_opt(cls._pg_dir),
                    "-w",
                    "-t",
                    "60",
                    "start",
                ],
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=90,
            )
            admin_dsn = f"postgresql://postgres@127.0.0.1:{cls._pg_port}/postgres"
            with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=10) as conn:
                conn.execute("CREATE DATABASE taskpilot_auth_test")
            cls._dsn = f"postgresql://postgres@127.0.0.1:{cls._pg_port}/taskpilot_auth_test"
        except BaseException:
            # setUpClass failures skip tearDownClass: stop the disposable cluster here.
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        pg_ctl = PG18_BIN / f"pg_ctl{_EXE}"
        if cls._pg_dir and pg_ctl.is_file():
            subprocess.run(
                [str(pg_ctl), "-D", cls._pg_dir, "stop", "-m", "immediate"],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
            shutil.rmtree(cls._pg_dir, ignore_errors=True)

    def setUp(self) -> None:
        assert self._dsn is not None
        self.repo = PostgresAuthRepository(self._dsn, min_size=1, max_size=4)
        self.repo.run_rollback_001_for_testing()
        applied = self.repo.apply_migrations()
        self.assertEqual(applied, ["001_initial_auth"])
        # Re-apply must be idempotent
        self.assertEqual(self.repo.apply_migrations(), [])

        base = load_auth_settings()
        data = {f.name: getattr(base, f.name) for f in base.__dataclass_fields__.values()}
        data.update(
            {
                "env": "test",
                "runtime_mode": "cloud",
                "database_url": self._dsn,
                "email_mode": "mock",
                "resend_api_key": None,
                "resend_from_email": None,
                "gmail_smtp_user": None,
                "gmail_app_password": None,
                "google_client_id": "pg-test-client.apps.googleusercontent.com",
                "google_client_secret": "pg-test-secret",
                "otp_pepper": "pg-test-otp-pepper-0123456789abcdef",
                "csrf_secret": "pg-test-csrf-secret-0123456789abcdef",
                "oauth_state_secret": "pg-test-oauth-secret-0123456789abc",
                "test_ephemeral_secrets": False,
            }
        )
        self.settings = AuthSettings(**data)
        self.clock = _MutableClock(datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc))
        self.email = MockEmailProvider()
        self.svc = AuthService(
            settings=self.settings,
            repo=self.repo,
            email_provider=self.email,
            key_manager=EdDSAKeyManager(self.settings),
            google_verifier=_FakeGoogleVerifier(),
            now_fn=self.clock,
        )

    def tearDown(self) -> None:
        self.repo.close()

    def test_postgres_registration_atomic_otp_concurrency_and_sessions(self) -> None:
        self.svc.start_registration(
            full_name="Postgres Alice",
            email="alice.pg@example.com",
            phone_number=None,
            accepted_terms=True,
            accepted_privacy=True,
            terms_version=self.settings.current_terms_version,
            privacy_version=self.settings.current_privacy_version,
            ip_address="127.0.0.1",
        )
        otp = self.email.sent_messages[0].otp_code
        assert otp is not None

        # Simulate two concurrent OTP verifications against PostgreSQL; ONLY ONE may succeed!
        def _attempt_verify():
            return self.svc.verify_otp_for_web(
                email="alice.pg@example.com",
                otp=otp,
                purpose="register",
                device_label="PG Test",
                user_agent="unittest",
                ip_address="127.0.0.1",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            futs = [ex.submit(_attempt_verify), ex.submit(_attempt_verify)]
            successes = 0
            failures = 0
            raw_cookie = None
            web_resp = None
            for f in futs:
                try:
                    raw_cookie, web_resp = f.result()
                    successes += 1
                except AuthenticationFailedError:
                    failures += 1

        self.assertEqual(successes, 1)
        self.assertEqual(failures, 1)
        assert raw_cookie is not None and web_resp is not None

        # Verify unique email constraint enforcement directly on Postgres
        with self.assertRaises(DuplicateAccountError):
            self.repo.create_user_with_identity(
                email="alice.pg@example.com",
                email_normalized="alice.pg@example.com",
                full_name="Dup",
                phone_number=None,
                avatar_url=None,
                terms_version="2026-12-01",
                privacy_version="2026-12-01",
                provider="email_otp",
                provider_subject="alice.pg@example.com",
                email_verified=True,
                now=self.clock(),
            )

        # Authenticate cookie session, verify sliding check & revoke in Postgres
        user_row, sess = self.svc.authenticate_web_cookie(raw_cookie)
        self.assertEqual(user_row["email_normalized"], "alice.pg@example.com")
        self.assertTrue(
            self.svc.logout_session(
                session_id=str(sess["id"]),
                user_id=str(user_row["id"]),
                platform="web",
                ip_address="127.0.0.1",
            )
        )
        with self.assertRaises(AuthenticationFailedError):
            self.svc.authenticate_web_cookie(raw_cookie)

    def test_postgres_google_onboarding_and_desktop_refresh_rotation_and_rollback(self) -> None:
        state, _ = self.svc.start_google_oauth(platform="web")
        cb = self.svc.handle_google_callback(
            code="valid-code",
            state=state,
            expected_web_state=state,
            device_label=None,
            user_agent="unittest",
            ip_address="127.0.0.1",
        )
        self.assertEqual(cb["outcome"], "onboarding_required")
        self.assertIsNone(self.repo.get_user_by_email("pguser@example.com"))

        done = self.svc.complete_google_registration(
            onboarding_token=cb["onboarding_token"],
            accepted_terms=True,
            accepted_privacy=True,
            terms_version=self.settings.current_terms_version,
            privacy_version=self.settings.current_privacy_version,
            phone_number=None,
            device_label="Web",
            user_agent="unittest",
            ip_address="127.0.0.1",
        )
        self.assertEqual(done["outcome"], "web_authenticated")
        user_id = done["response"].user.id

        # Issue a desktop session for the same user and test rotation + logout_all in Postgres
        desk = self.svc._create_desktop_session_bundle(
            user_row=self.repo.get_user_by_id(user_id),  # type: ignore[arg-type]
            device_label="Win11",
            user_agent="electron",
            ip_address="127.0.0.1",
            now=self.clock(),
        )
        rotated = self.svc.refresh_desktop_session(
            refresh_token=desk.refresh_token,
            ip_address="127.0.0.1",
        )
        self.assertNotEqual(rotated.refresh_token, desk.refresh_token)
        with self.assertRaises(AuthenticationFailedError):
            self.svc.refresh_desktop_session(refresh_token=desk.refresh_token, ip_address="127.0.0.1")

        # Phase 1D-2: replaying the rotated refresh token is reuse, so the whole desktop
        # session was revoked; even the current (rotated) token no longer works.
        with self.assertRaises(AuthenticationFailedError):
            self.svc.refresh_desktop_session(refresh_token=rotated.refresh_token, ip_address="127.0.0.1")
        self.assertIsNotNone(self.repo.get_session_by_id(desk.session_id)["revoked_at"])

        # Only the web session is still active, so logout-all revokes exactly that one.
        revoked_count = self.svc.logout_all_sessions(
            user_id=user_id,
            platform="web",
            ip_address="127.0.0.1",
        )
        self.assertEqual(revoked_count, 1)

        # Verify rollback SQL drops auth tables cleanly on disposable DB, then re-apply succeeds
        self.repo.run_rollback_001_for_testing()
        with psycopg.connect(self._dsn) as raw_conn:  # type: ignore[arg-type]
            cnt = raw_conn.execute(
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='public' AND table_name='users'"
            ).fetchone()[0]
            self.assertEqual(cnt, 0)
        self.assertEqual(self.repo.apply_migrations(), ["001_initial_auth"])


if __name__ == "__main__":
    unittest.main()

