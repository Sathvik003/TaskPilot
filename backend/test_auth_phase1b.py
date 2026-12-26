"""
TaskPilot Phase 1B: Cloud Authentication Unit & Security Test Suite
-----------------------------------------------------------------
Validates:
- Configuration validation & placeholder secret rejection in production
- Registration OTP flow with mandatory Terms/Privacy + Welcome email (MockEmailProvider)
- Passwordless OTP login, anti-enumeration, HMAC hashing, expiry, 5-attempt lockout, single-use replay
- OTP rate limiting (cooldown, hourly email cap, IP window cap)
- Google OAuth/OIDC validation (PKCE, state, nonce, aud, iss, email_verified) & post-OAuth consent gate
- EdDSA JWT signing, 72h offline lease, JWKS publication & public-key verification
- Web HttpOnly/SameSite cookie flags, CSRF header/origin checks, session rotation, expiry, revocation
- Compatibility with existing TaskPilot X-TaskPilot-Token and routes
"""

from __future__ import annotations

import io
import logging
import os
import re
import smtplib
import socket
import ssl
import sys
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import patch

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main  # noqa: E402
from auth.config import AuthSettings, load_auth_settings  # noqa: E402
from auth.crypto import EdDSAKeyManager, hash_opaque_token, pkce_s256_challenge  # noqa: E402
from auth.db import SQLiteAuthRepository  # noqa: E402
from auth.dependencies import resolve_client_ip, set_auth_service_for_testing  # noqa: E402
from auth.email_service import (  # noqa: E402
    EMAIL_NOT_CONFIGURED_MESSAGE,
    EMAIL_SEND_FAILED_MESSAGE,
    EMAIL_UNAVAILABLE_MESSAGE,
    EmailDeliveryError,
    MockEmailProvider,
    ResendEmailProvider,
)
from auth.google_oidc import DefaultGoogleOIDCVerifier, GoogleOAuthError, VerifiedGoogleClaims  # noqa: E402
from auth.service import AuthService  # noqa: E402


def _make_settings(**overrides: Any) -> AuthSettings:
    base = load_auth_settings()
    data = {f.name: getattr(base, f.name) for f in base.__dataclass_fields__.values()}
    data.update(
        {
            "env": "test",
            "runtime_mode": "cloud",
            "database_url": None,
            "email_mode": "mock",
            # Never let a test pick up the developer's real Resend key from backend/.env
            "resend_api_key": None,
            "resend_from_email": None,
            "gmail_smtp_user": None,
            "gmail_app_password": None,
            "google_client_id": "test-google-client-id.apps.googleusercontent.com",
            "google_client_secret": "test-google-client-secret",
            "google_redirect_uri": "http://127.0.0.1:8000/api/auth/google/callback",
            "otp_pepper": "test-otp-pepper-32bytes-0123456789abcdef",
            "csrf_secret": "test-csrf-secret-32bytes-0123456789abcdef",
            "oauth_state_secret": "test-oauth-state-secret-32bytes-0123456",
            "cookie_secure": False,
            "cookie_domain": None,
            "otp_cooldown_seconds": 60,
            "otp_hourly_email_limit": 5,
            "otp_ip_window_seconds": 900,
            "otp_ip_window_limit": 15,
            "test_ephemeral_secrets": False,
        }
    )
    data.update(overrides)
    return AuthSettings(**data)


# Phase 4: the browser-facing settings a valid staging/production deployment must have.
# Free service domains: the web app proxies /api/* (and the Google callback) to the API.
PRODUCTION_SITE: Dict[str, Any] = {
    "google_redirect_uri": "https://taskpilot-web.vercel.app/api/auth/google/callback",
    "cors_allowed_origins": ("https://taskpilot-web.vercel.app",),
    "trusted_hosts": ("taskpilot-api.onrender.com",),
    "web_app_base_url": "https://taskpilot-web.vercel.app",
    "token_issuer": "https://taskpilot-api.onrender.com",
    "token_issuer_configured": True,
    "oauth_state_secret_configured": True,
}

FAKE_RESEND_KEY = "re_unit_test_fake_key_not_real_0000"
# Phase 1D-2: desktop Google sign-in requires a client-generated state (32-128 base64url chars).
DESKTOP_CLIENT_STATE = "desktopClientState_0123456789abcdefABCDEF"


class _FakeResendResponse:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


GMAIL_SENDER = "taskpilot.sender@gmail.com"
FAKE_APP_PASSWORD = "abcdwxyzabcdwxyz"  # 16 chars, like a real Google App Password
FIXED_OTP = "975310"


def _gmail_settings(**overrides: Any) -> AuthSettings:
    data: Dict[str, Any] = {
        "env": "development",
        "email_mode": "gmail",
        "gmail_smtp_user": GMAIL_SENDER,
        "gmail_app_password": FAKE_APP_PASSWORD,
        "gmail_smtp_host": "smtp.gmail.com",
        "gmail_smtp_port": 587,
    }
    data.update(overrides)
    return _make_settings(**data)


def _make_fake_smtp(*, raise_on: str | None = None, exc: BaseException | None = None, refused: Any = None):
    """A stand-in for smtplib.SMTP that records every step and never touches the network."""
    rec: Dict[str, Any] = {"connections": [], "messages": [], "login": None, "tls_context": None}

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            self.steps: list = []
            rec["connections"].append({"host": host, "port": port, "timeout": timeout, "steps": self.steps})
            if raise_on == "connect":
                raise exc  # type: ignore[misc]

        def __enter__(self) -> "FakeSMTP":
            return self

        def __exit__(self, *exc_info: Any) -> bool:
            self.steps.append("quit")
            return False

        def _step(self, name: str) -> None:
            self.steps.append(name)
            if raise_on == name:
                raise exc  # type: ignore[misc]

        def ehlo(self) -> None:
            self._step("ehlo")

        def starttls(self, context: Any = None) -> None:
            rec["tls_context"] = context
            self._step("starttls")

        # No login(): the provider must use one explicit auth() call (see GmailSMTPEmailProvider._send).
        user: Any = None
        password: Any = None

        def auth_plain(self, challenge: Any = None) -> str:
            return f"\0{self.user}\0{self.password}"

        def auth(self, mechanism: str, authobject: Any, *, initial_response_ok: bool = True) -> None:
            rec["auth_mechanism"] = mechanism
            rec["login"] = (self.user, self.password)
            assert authobject() == f"\0{self.user}\0{self.password}"
            self._step("login")

        def send_message(self, msg: Any) -> Any:
            self._step("send")
            rec["messages"].append(msg)
            return refused or {}

    return FakeSMTP, rec


def _mail_parts(msg: Any) -> tuple:
    return msg.get_body(("plain",)).get_content(), msg.get_body(("html",)).get_content()


def _extract_otp(text: str) -> str:
    match = re.search(r"\b(\d{6})\b", text)
    assert match, "no 6-digit code in email body"
    return match.group(1)


@contextmanager
def _capture_terminal():
    """Captures everything that could reach the backend terminal: every log record
    (any logger, any level) plus stdout and stderr."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            yield lambda: buf.getvalue() + out.getvalue() + err.getvalue()
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: Any) -> None:
        self.now = self.now + timedelta(**kwargs)


class _FakeGoogleVerifier:
    def __init__(self, claims: VerifiedGoogleClaims) -> None:
        self.claims = claims
        self.last_nonce = None

    def build_authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        self.last_nonce = nonce
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}&nonce={nonce}&code_challenge={code_challenge}"

    def exchange_and_verify(self, *, code: str, code_verifier: str, expected_nonce: str) -> VerifiedGoogleClaims:
        if code == "bad-code":
            raise GoogleOAuthError("Invalid authorization code.")
        if self.last_nonce and expected_nonce != self.last_nonce:
            raise GoogleOAuthError("Nonce mismatch.")
        return self.claims


class AuthPhase1BUnitAndSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _MutableClock(datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc))
        self.repo = SQLiteAuthRepository(":memory:")
        self.repo.apply_migrations()
        self.email = MockEmailProvider()
        self.settings = _make_settings()
        self.key_manager = EdDSAKeyManager(self.settings)
        self.google_claims = VerifiedGoogleClaims(
            sub="google-sub-123456",
            email="Alice@Example.com",
            email_normalized="alice@example.com",
            email_verified=True,
            full_name="Alice Example",
            avatar_url="https://example.com/avatar.png",
        )
        self.google_verifier = _FakeGoogleVerifier(self.google_claims)
        self.svc = AuthService(
            settings=self.settings,
            repo=self.repo,
            email_provider=self.email,
            key_manager=self.key_manager,
            google_verifier=self.google_verifier,
            now_fn=self.clock,
        )
        set_auth_service_for_testing(self.svc)
        self.client = TestClient(main.app)

        # Safety net: no test may ever reach the real Resend API. Individual tests
        # replace this with their own fake; anything that slips through is recorded
        # (welcome-email errors are swallowed by the service, so raising is not enough).
        self.real_network_calls: list = []

        def _blocked_post(url: str, **kwargs: Any) -> Any:
            self.real_network_calls.append(url)
            raise requests.ConnectionError("Blocked: tests must not call the real email API")

        guard = patch("auth.email_service.requests.post", side_effect=_blocked_post)
        guard.start()
        self.addCleanup(guard.stop)

        def _blocked_smtp(host: str, *args: Any, **kwargs: Any) -> Any:
            self.real_network_calls.append(f"smtp://{host}")
            raise ConnectionRefusedError("Blocked: tests must not open real SMTP connections")

        smtp_guard = patch("auth.email_service.smtplib.SMTP", side_effect=_blocked_smtp)
        smtp_guard.start()
        self.addCleanup(smtp_guard.stop)

    def tearDown(self) -> None:
        set_auth_service_for_testing(None)
        self.repo.close()
        self.assertEqual(self.real_network_calls, [], "a test tried to reach a real email service")

    def test_production_config_validation_fails_without_secrets(self) -> None:
        bad_prod = _make_settings(
            env="production",
            email_mode="resend",
            resend_api_key="CHANGE_ME_RESEND_API_KEY",
            resend_from_email="noreply@taskpilot.com",
            database_url="",
            jwt_private_key_pem=None,
            cookie_secure=True,
            test_ephemeral_secrets=True,
        )
        with self.assertRaises(RuntimeError):
            bad_prod.validate_for_startup()

        # Generate valid Ed25519 PEM for positive prod validation
        priv = ed25519.Ed25519PrivateKey.generate()
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        good_prod = _make_settings(
            env="production",
            email_mode="resend",
            resend_api_key="re_live_mocked_unit_key",
            resend_from_email="noreply@taskpilot.com",
            database_url="postgresql://user:pass@db.example.com:5432/taskpilot?sslmode=require",
            jwt_private_key_pem=pem,
            cookie_secure=True,
            test_ephemeral_secrets=False,
            **PRODUCTION_SITE,
        )
        good_prod.validate_for_startup()

    def test_registration_requires_terms_and_verifies_otp_before_account_creation(self) -> None:
        bad = self.client.post(
            "/api/auth/register/start",
            json={
                "full_name": "Bob Tester",
                "email": "bob@example.com",
                "accepted_terms": False,
                "accepted_privacy": True,
            },
        )
        self.assertEqual(bad.status_code, 400)

        ok = self.client.post(
            "/api/auth/register/start",
            json={
                "full_name": "Bob Tester",
                "email": "Bob@Example.com",
                "phone_number": "+1 555-0100",
                "accepted_terms": True,
                "accepted_privacy": True,
            },
        )
        self.assertEqual(ok.status_code, 200)
        # Account does NOT exist yet before OTP verification
        self.assertIsNone(self.repo.get_user_by_email("bob@example.com"))
        self.assertEqual(len(self.email.sent_messages), 1)
        otp_code = self.email.sent_messages[0].otp_code
        self.assertIsNotNone(otp_code)

        # Verify plaintext OTP is never stored in email_otp_challenges
        row = self.repo._conn.execute(
            "SELECT otp_hmac FROM email_otp_challenges WHERE email_normalized = 'bob@example.com'"
        ).fetchone()
        self.assertNotIn(otp_code, row["otp_hmac"])

        verify = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "bob@example.com", "otp": otp_code, "purpose": "register"},
        )
        self.assertEqual(verify.status_code, 200)
        body = verify.json()
        self.assertTrue(body["authenticated"])
        self.assertEqual(body["user"]["terms_version"], self.settings.current_terms_version)
        self.assertEqual(body["user"]["privacy_version"], self.settings.current_privacy_version)
        self.assertIn("HttpOnly", verify.headers.get("set-cookie", ""))
        self.assertIn("samesite=lax", verify.headers.get("set-cookie", "").lower())

        # Welcome email sent after successful verification
        self.assertEqual(len(self.email.sent_messages), 2)
        self.assertEqual(self.email.sent_messages[1].kind, "welcome")

        # Single-use replay rejected
        replay = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "bob@example.com", "otp": otp_code, "purpose": "register"},
        )
        self.assertEqual(replay.status_code, 401)

    def test_otp_anti_enumeration_lockout_expiry_and_rate_limits(self) -> None:
        # Request OTP for unknown email vs existing email -> identical 200 payload
        r_unknown = self.client.post("/api/auth/otp/request", json={"email": "nobody@example.com"})
        self.assertEqual(r_unknown.status_code, 200)
        # One delivery attempt to the address either way: a notice, never a code.
        self.assertEqual([m.kind for m in self.email.sent_messages], ["notice"])
        self.assertIsNone(self.email.sent_messages[0].otp_code)

        # Cooldown applies even to unknown email (zero enumeration oracle)
        r_cooldown = self.client.post("/api/auth/otp/request", json={"email": "nobody@example.com"})
        self.assertEqual(r_cooldown.status_code, 429)
        self.assertIn("retry-after", {k.lower() for k in r_cooldown.headers.keys()})

        # Create real user
        self.repo.create_user_with_identity(
            email="carol@example.com",
            email_normalized="carol@example.com",
            full_name="Carol",
            phone_number=None,
            avatar_url=None,
            terms_version="2026-12-01",
            privacy_version="2026-12-01",
            provider="email_otp",
            provider_subject="carol@example.com",
            email_verified=True,
            now=self.clock(),
        )
        r_known = self.client.post("/api/auth/otp/request", json={"email": "carol@example.com"})
        self.assertEqual(r_known.status_code, 200)
        self.assertEqual(r_known.json()["message"], r_unknown.json()["message"])
        valid_otp = self.email.sent_messages[-1].otp_code
        wrong_otp = "000000" if valid_otp != "000000" else "999999"

        # 5 wrong attempts lock out the challenge
        for i in range(5):
            fail = self.client.post(
                "/api/auth/otp/verify",
                json={"email": "carol@example.com", "otp": wrong_otp, "purpose": "login"},
            )
            self.assertEqual(fail.status_code, 401)
            if i == 4:
                self.assertIn("Too many failed attempts", fail.json()["detail"])

        # Even valid OTP fails once locked
        after_lock = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "carol@example.com", "otp": valid_otp, "purpose": "login"},
        )
        self.assertEqual(after_lock.status_code, 401)

        # Advance past cooldown and test OTP expiration + hourly rate limit
        for _ in range(4):
            self.clock.advance(seconds=61)
            res = self.client.post("/api/auth/otp/request", json={"email": "carol@example.com"})
            self.assertEqual(res.status_code, 200)

        # 6th send within the same hour blocked with 429
        self.clock.advance(seconds=61)
        hourly_cap = self.client.post("/api/auth/otp/request", json={"email": "carol@example.com"})
        self.assertEqual(hourly_cap.status_code, 429)

        # Expired OTP rejection on latest challenge
        expired_otp = self.email.sent_messages[-1].otp_code
        self.clock.advance(minutes=11)
        exp_resp = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "carol@example.com", "otp": expired_otp, "purpose": "login"},
        )
        self.assertEqual(exp_resp.status_code, 401)
        self.assertIn("expired", exp_resp.json()["detail"].lower())

    def test_google_post_oauth_consent_gate_and_oidc_validation(self) -> None:
        # 1. Start Web OAuth
        start = self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        self.assertEqual(start.status_code, 302)
        state = self.client.cookies.get("tp_oauth_tx")
        self.assertIsNotNone(state)

        # 2. Callback without matching state fails: web users are sent back to the app
        #    with a short error code (no session cookie is issued).
        bad_state = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state=wrong-state",
            follow_redirects=False,
        )
        self.assertEqual(bad_state.status_code, 302)
        self.assertTrue(bad_state.headers["location"].endswith("/?auth_error=google_failed"))
        self.assertNotIn(self.settings.cookie_name, bad_state.cookies)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        # 3. Real callback redirects to post-OAuth onboarding consent (user NOT yet created!)
        cb = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={state}",
            follow_redirects=False,
        )
        self.assertEqual(cb.status_code, 302)
        self.assertIn("/auth/consent?onboarding_token=", cb.headers["location"])
        onboarding_token = cb.headers["location"].split("onboarding_token=", 1)[1]
        self.assertIsNone(self.repo.get_user_by_email("alice@example.com"))

        # 4. Completing onboarding without accepting terms fails (400)
        no_consent = self.client.post(
            "/api/auth/google/complete-registration",
            json={
                "onboarding_token": onboarding_token,
                "accepted_terms": False,
                "accepted_privacy": True,
            },
        )
        self.assertEqual(no_consent.status_code, 400)
        self.assertIsNone(self.repo.get_user_by_email("alice@example.com"))

        # 5. Accepting terms & privacy creates account + session + welcome email
        complete = self.client.post(
            "/api/auth/google/complete-registration",
            json={
                "onboarding_token": onboarding_token,
                "accepted_terms": True,
                "accepted_privacy": True,
            },
        )
        self.assertEqual(complete.status_code, 200)
        self.assertTrue(complete.json()["authenticated"])
        self.assertIsNotNone(self.repo.get_user_by_email("alice@example.com"))
        self.assertEqual(self.email.sent_messages[-1].kind, "welcome")

        # 6. Verify strict Google ID token claims validation helper directly
        verifier = DefaultGoogleOIDCVerifier(self.settings)

        class _FakeIdTokenMod:
            def __init__(self, claims: Dict[str, Any]) -> None:
                self._claims = claims

            def verify_oauth2_token(
                self, token: str, req: Any, audience: str, clock_skew_in_seconds: int = 0
            ) -> Dict[str, Any]:
                # Small, bounded tolerance only (signature/audience/expiry still checked).
                assert clock_skew_in_seconds == 10, clock_skew_in_seconds
                return self._claims

        with self.assertRaises(GoogleOAuthError):
            verifier.verify_raw_id_token(
                "tok",
                expected_nonce="n1",
                id_token_module=_FakeIdTokenMod(
                    {
                        "iss": "https://accounts.google.com",
                        "aud": self.settings.google_client_id,
                        "nonce": "n1",
                        "email_verified": False,
                        "sub": "s1",
                        "email": "u@example.com",
                    }
                ),
            )
        with self.assertRaises(GoogleOAuthError):
            verifier.verify_raw_id_token(
                "tok",
                expected_nonce="n1",
                id_token_module=_FakeIdTokenMod(
                    {
                        "iss": "https://evil.example.com",
                        "aud": self.settings.google_client_id,
                        "nonce": "n1",
                        "email_verified": True,
                        "sub": "s1",
                        "email": "u@example.com",
                    }
                ),
            )

    def test_desktop_jwt_jwks_refresh_rotation_and_revocation(self) -> None:
        # Register + verify desktop session
        self.client.post(
            "/api/auth/register/start",
            json={
                "full_name": "Desk User",
                "email": "desk@example.com",
                "accepted_terms": True,
                "accepted_privacy": True,
            },
        )
        otp = self.email.sent_messages[0].otp_code
        desk_resp = self.client.post(
            "/api/auth/desktop/otp/verify",
            json={"email": "desk@example.com", "otp": otp, "purpose": "register"},
        )
        self.assertEqual(desk_resp.status_code, 200)
        data = desk_resp.json()
        access_jwt = data["access_jwt"]
        offline_lease = data["desktop_offline_lease"]
        refresh1 = data["refresh_token"]

        # Verify EdDSA JWTs solely via published JWKS endpoint
        jwks = self.client.get("/api/auth/jwks").json()
        claims_access = EdDSAKeyManager.verify_jwt_with_jwks(
            access_jwt, jwks, audience="taskpilot-api"
        )
        claims_lease = EdDSAKeyManager.verify_jwt_with_jwks(
            offline_lease, jwks, audience="taskpilot-desktop-offline"
        )
        self.assertEqual(claims_access["sub"], data["user"]["id"])
        self.assertEqual(claims_lease["exp"] - claims_lease["iat"], 72 * 3600)

        # Bearer auth works on /api/auth/me
        me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {access_jwt}"})
        self.assertEqual(me.status_code, 200)

        # Refresh rotation issues new refresh token and invalidates old refresh token
        ref = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": refresh1})
        self.assertEqual(ref.status_code, 200)
        refresh2 = ref.json()["refresh_token"]
        self.assertNotEqual(refresh1, refresh2)

        replay_old = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": refresh1})
        self.assertEqual(replay_old.status_code, 401)

        # Desktop logout revokes session
        lo = self.client.post("/api/auth/desktop/logout", json={"refresh_token": refresh2})
        self.assertEqual(lo.status_code, 200)
        after_rev = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": refresh2})
        self.assertEqual(after_rev.status_code, 401)

        # PKCE exchange validation test
        code_verifier = "a" * 64
        challenge = pkce_s256_challenge(code_verifier)
        g_start = self.client.get(
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49999/callback&code_challenge={challenge}&state={DESKTOP_CLIENT_STATE}",
            follow_redirects=False,
        )
        self.assertEqual(g_start.status_code, 302)
        bad_redir = self.client.get(
            f"/api/auth/google/start?platform=desktop&redirect_uri=https://evil.com/callback&code_challenge={challenge}&state={DESKTOP_CLIENT_STATE}",
            follow_redirects=False,
        )
        self.assertEqual(bad_redir.status_code, 400)

    def test_web_csrf_origin_session_expiry_and_existing_organizer_compatibility(self) -> None:
        # Existing organizer auth-token remains untouched
        legacy_tok = self.client.get("/organizer/auth-token")
        self.assertEqual(legacy_tok.status_code, 200)
        self.assertIn("token", legacy_tok.json())

        self.client.post(
            "/api/auth/register/start",
            json={
                "full_name": "Web User",
                "email": "web@example.com",
                "accepted_terms": True,
                "accepted_privacy": True,
            },
        )
        otp = self.email.sent_messages[0].otp_code
        login = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "web@example.com", "otp": otp, "purpose": "register"},
        )
        csrf_token = login.json()["csrf_token"]

        # Logout without CSRF header -> 403
        no_csrf = self.client.post("/api/auth/logout")
        self.assertEqual(no_csrf.status_code, 403)

        # Logout with disallowed Origin -> 403
        bad_origin = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token, "Origin": "https://evil.example.com"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Session idle expiration enforced cleanly
        self.clock.advance(seconds=self.settings.web_session_idle_seconds + 5)
        expired_me = self.client.get("/api/auth/me")
        self.assertEqual(expired_me.status_code, 401)

        # Fresh login + valid CSRF logout revokes session immediately
        self.client.post("/api/auth/otp/request", json={"email": "web@example.com"})
        otp2 = self.email.sent_messages[-1].otp_code
        login2 = self.client.post(
            "/api/auth/otp/verify",
            json={"email": "web@example.com", "otp": otp2, "purpose": "login"},
        )
        csrf2 = login2.json()["csrf_token"]
        good_logout = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf2, "Origin": "http://localhost:5174"},
        )
        self.assertEqual(good_logout.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_resend_provider_mocked_and_desktop_google_pkce_and_ip_rate_limit(self) -> None:
        # 1. Mocked ResendEmailProvider transport test
        resend = ResendEmailProvider(api_key="re_test_dummy_key", from_email="noreply@taskpilot.com")
        with patch("auth.email_service.requests.post") as mock_post:
            mock_post.return_value.status_code = 200
            resend.send_otp_email(
                to_email="u@example.com",
                full_name="Test U",
                otp_code="123456",
                purpose="login",
                ttl_minutes=10,
            )
            self.assertTrue(mock_post.called)
            call_kwargs = mock_post.call_args.kwargs
            self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer re_test_dummy_key")
            self.assertEqual(call_kwargs["json"]["from"], "noreply@taskpilot.com")

            mock_post.return_value.status_code = 500
            with self.assertRaises(EmailDeliveryError):
                resend.send_welcome_email(to_email="u@example.com", full_name="Test U")

        # 2. Full Desktop Google PKCE flow + onboarding consent + exchange
        code_verifier = "pkce_verifier_" + ("x" * 50)
        challenge = pkce_s256_challenge(code_verifier)
        g_start = self.client.get(
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49999/callback&code_challenge={challenge}&state={DESKTOP_CLIENT_STATE}",
            follow_redirects=False,
        )
        self.assertEqual(g_start.status_code, 302)
        state = g_start.headers["location"].split("state=", 1)[1].split("&", 1)[0]

        g_cb = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={state}",
            follow_redirects=False,
        )
        self.assertEqual(g_cb.status_code, 302)
        self.assertIn("onboarding_token=", g_cb.headers["location"])
        onb_token = g_cb.headers["location"].split("onboarding_token=", 1)[1].split("&", 1)[0]

        comp = self.client.post(
            "/api/auth/google/complete-registration",
            json={
                "onboarding_token": onb_token,
                "accepted_terms": True,
                "accepted_privacy": True,
                "code_verifier": code_verifier,
            },
        )
        self.assertEqual(comp.status_code, 200)
        desk_code = comp.json()["code"]
        self.assertTrue(desk_code)

        # Wrong PKCE verifier rejected
        bad_ex = self.client.post(
            "/api/auth/desktop/exchange",
            json={"code": desk_code, "code_verifier": "wrong_" + ("y" * 50)},
        )
        self.assertEqual(bad_ex.status_code, 401)

        # Correct PKCE verifier fails if code already consumed above (single-use code!) -> create second login for existing user
        code_verifier2 = "pkce_verifier_" + ("z" * 50)
        challenge2 = pkce_s256_challenge(code_verifier2)
        g_start2 = self.client.get(
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49998/callback&code_challenge={challenge2}&state={DESKTOP_CLIENT_STATE}",
            follow_redirects=False,
        )
        state2 = g_start2.headers["location"].split("state=", 1)[1].split("&", 1)[0]
        g_cb2 = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={state2}",
            follow_redirects=False,
        )
        self.assertEqual(g_cb2.status_code, 302)
        desk_code2 = g_cb2.headers["location"].split("code=", 1)[1].split("&", 1)[0]
        good_ex = self.client.post(
            "/api/auth/desktop/exchange",
            json={"code": desk_code2, "code_verifier": code_verifier2},
        )
        self.assertEqual(good_ex.status_code, 200)
        self.assertTrue(good_ex.json()["authenticated"])

        # 3. IP-level sliding rate limit across 15 distinct emails -> 16th returns 429
        for i in range(15):
            r = self.client.post("/api/auth/otp/request", json={"email": f"ipuser{i}@example.com"})
            self.assertEqual(r.status_code, 200)
        blocked_ip = self.client.post("/api/auth/otp/request", json={"email": "ipuser15@example.com"})
        self.assertEqual(blocked_ip.status_code, 429)

    def test_phase1c_web_oauth_error_redirects_and_mock_never_logs_otp(self) -> None:
        # 1. Web user cancels on Google's consent page -> back to the app UI
        self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        state = self.client.cookies.get("tp_oauth_tx")
        self.assertIsNotNone(state)
        cancelled = self.client.get(
            "/api/auth/google/callback?error=access_denied&state=x", follow_redirects=False
        )
        self.assertEqual(cancelled.status_code, 302)
        self.assertEqual(
            cancelled.headers["location"],
            f"{self.settings.web_app_base_url}/?auth_error=google_cancelled",
        )
        # The legitimate in-progress transaction was not destroyed by the failed callback
        self.assertEqual(self.client.cookies.get("tp_oauth_tx"), state)

        # 2. Flows without the web cookie (desktop loopback) keep JSON errors
        self.client.cookies.clear()
        self.assertEqual(
            self.client.get("/api/auth/google/callback?error=access_denied").status_code, 400
        )
        self.assertEqual(
            self.client.get("/api/auth/google/callback?code=c&state=unknown-state").status_code, 401
        )

        # 3. The test-only mock provider never prints or logs the OTP code
        mock = MockEmailProvider()
        with _capture_terminal() as terminal:
            mock.send_otp_email(
                to_email="x@example.com", full_name="X", otp_code="135790", purpose="login", ttl_minutes=10
            )
        self.assertNotIn("135790", terminal())
        self.assertEqual(mock.sent_messages[-1].otp_code, "135790")  # in-memory only, for tests

    # ------------------------------------------------------------------
    # Real email delivery (Resend) - all HTTP calls are faked, no email is sent
    # ------------------------------------------------------------------

    def _use_provider(self, provider: Any, settings: AuthSettings | None = None) -> AuthService:
        repo = SQLiteAuthRepository(":memory:")
        repo.apply_migrations()
        self.addCleanup(repo.close)
        svc = AuthService(
            settings=settings or self.settings,
            repo=repo,
            email_provider=provider,
            key_manager=self.key_manager,
            google_verifier=self.google_verifier,
            now_fn=self.clock,
        )
        set_auth_service_for_testing(svc)
        return svc

    @staticmethod
    def _register_payload(email: str) -> Dict[str, Any]:
        return {
            "full_name": "Gmail User",
            "email": email,
            "accepted_terms": True,
            "accepted_privacy": True,
        }

    def test_resend_delivers_otp_to_the_entered_address_without_logging_secrets(self) -> None:
        resend = ResendEmailProvider(api_key=FAKE_RESEND_KEY, from_email="TaskPilot <onboarding@resend.dev>")
        self._use_provider(resend)
        with patch("auth.email_service.requests.post") as mock_post, _capture_terminal() as terminal:
            mock_post.return_value = _FakeResendResponse(200, {"id": "email-id-1"})
            r = self.client.post("/api/auth/register/start", json=self._register_payload("New.User@Gmail.com"))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_post.call_count, 1)
            call = mock_post.call_args
            self.assertEqual(call.args[0], "https://api.resend.com/emails")
            self.assertEqual(call.kwargs["headers"]["Authorization"], f"Bearer {FAKE_RESEND_KEY}")
            sent = call.kwargs["json"]
            self.assertEqual(sent["to"], ["New.User@Gmail.com"])  # exactly what the user typed
            self.assertEqual(sent["from"], "TaskPilot <onboarding@resend.dev>")
            self.assertIn("Verify your email", sent["subject"])
            code = _extract_otp(sent["text"])
            self.assertIn(code, sent["html"])
            self.assertIn("expires in 10 minutes", sent["text"])

            # The delivered code really works, and the welcome email goes to the same address
            verify = self.client.post(
                "/api/auth/otp/verify",
                json={"email": "new.user@gmail.com", "otp": code, "purpose": "register"},
            )
            self.assertEqual(verify.status_code, 200)
            self.assertEqual(mock_post.call_count, 2)
            welcome = mock_post.call_args.kwargs["json"]
            self.assertEqual(welcome["subject"], "Welcome to TaskPilot")
            self.assertEqual(welcome["to"], ["New.User@Gmail.com"])

        output = terminal()
        for secret in (code, FAKE_RESEND_KEY, "New.User@Gmail.com", "new.user@gmail.com"):
            self.assertNotIn(secret, output)

    def test_resend_failures_return_clear_503_and_never_leak_details(self) -> None:
        resend = ResendEmailProvider(api_key=FAKE_RESEND_KEY, from_email="TaskPilot <onboarding@resend.dev>")
        svc = self._use_provider(resend)
        owner_hint_email = "resend-owner@gmail.com"
        cases = [
            (
                "testing-sender restriction",
                _FakeResendResponse(
                    403,
                    {
                        "name": "validation_error",
                        "message": f"You can only send testing emails to your own email address ({owner_hint_email}).",
                    },
                ),
                "HTTP 403 validation_error",
                "only delivers to the email address of your Resend account",
                EMAIL_UNAVAILABLE_MESSAGE,
            ),
            ("bad key", _FakeResendResponse(401, {"name": "restricted_api_key"}), "HTTP 401", "RESEND_API_KEY",
             EMAIL_UNAVAILABLE_MESSAGE),
            ("server error", _FakeResendResponse(500, ValueError("not json")), "HTTP 500", "NOT sent",
             EMAIL_SEND_FAILED_MESSAGE),
            ("network", requests.ConnectionError("dns failure"), "could not be reached", "ConnectionError",
             EMAIL_SEND_FAILED_MESSAGE),
        ]
        for i, (label, outcome, expect_1, expect_2, expect_detail) in enumerate(cases):
            with self.subTest(label):
                captured: Dict[str, Any] = {}

                def fake_post(url: str, **kwargs: Any) -> Any:
                    captured.update(kwargs["json"])
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                email = f"user{i}@gmail.com"
                with patch("auth.email_service.requests.post", side_effect=fake_post), _capture_terminal() as terminal:
                    r = self.client.post("/api/auth/register/start", json=self._register_payload(email))
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["detail"], expect_detail)
                output = terminal()
                self.assertIn(expect_1, output)
                self.assertIn(expect_2, output)
                code = _extract_otp(captured["text"])
                for secret in (code, FAKE_RESEND_KEY, email, owner_hint_email):
                    self.assertNotIn(secret, output)
                    self.assertNotIn(secret, r.text)

        # Login code for an existing account: a failed send is a 503 too, never a fake "sent"
        good = MockEmailProvider()
        svc.email_provider = good
        self.client.post("/api/auth/register/start", json=self._register_payload("member@gmail.com"))
        otp = good.sent_messages[-1].otp_code
        self.client.post(
            "/api/auth/otp/verify", json={"email": "member@gmail.com", "otp": otp, "purpose": "register"}
        )
        self.client.cookies.clear()
        self.clock.advance(seconds=61)
        svc.email_provider = resend
        with patch("auth.email_service.requests.post", return_value=_FakeResendResponse(500, {})):
            r = self.client.post("/api/auth/otp/request", json={"email": "member@gmail.com"})
        self.assertEqual(r.status_code, 503)
        # Anti-enumeration: an unknown email with the same failing provider gets the identical
        # 503 (it receives a notice email attempt, so the outcome depends only on delivery).
        with patch("auth.email_service.requests.post", return_value=_FakeResendResponse(500, {})) as post:
            r2 = self.client.post("/api/auth/otp/request", json={"email": "nobody@gmail.com"})
        self.assertEqual(post.call_count, 1)
        self.assertEqual((r2.status_code, r2.json()), (r.status_code, r.json()))
        # ...and with a working provider both get the identical generic 200.
        self.clock.advance(seconds=61)
        with patch("auth.email_service.requests.post", return_value=_FakeResendResponse(200, {"id": "x"})):
            ok_known = self.client.post("/api/auth/otp/request", json={"email": "member@gmail.com"})
            ok_unknown = self.client.post("/api/auth/otp/request", json={"email": "nobody@gmail.com"})
        self.assertEqual((ok_known.status_code, ok_known.json()), (ok_unknown.status_code, ok_unknown.json()))
        self.assertEqual(ok_known.status_code, 200)

    def test_missing_resend_config_is_a_clear_error_never_a_mock_fallback(self) -> None:
        from auth.email_service import UnconfiguredEmailProvider, build_email_provider

        bad_configs = {
            "no key": dict(env="development", email_mode="resend", resend_api_key=None,
                           resend_from_email="TaskPilot <onboarding@resend.dev>"),
            "placeholder key": dict(env="development", email_mode="resend", resend_api_key="CHANGE_ME_RESEND_API_KEY",
                                    resend_from_email="TaskPilot <onboarding@resend.dev>"),
            "not a resend key": dict(env="development", email_mode="resend", resend_api_key="sk-something",
                                     resend_from_email="TaskPilot <onboarding@resend.dev>"),
            "no sender": dict(env="development", email_mode="resend", resend_api_key=FAKE_RESEND_KEY,
                              resend_from_email=None),
            "mock outside tests": dict(env="development", email_mode="mock"),
        }
        for label, overrides in bad_configs.items():
            with self.subTest(label):
                cfg = _make_settings(**overrides)
                cfg.validate_for_startup()  # backend still starts: organizer etc. keep working
                with _capture_terminal() as terminal:
                    provider = build_email_provider(cfg)
                self.assertIsInstance(provider, UnconfiguredEmailProvider)
                self.assertNotIsInstance(provider, MockEmailProvider)
                self.assertIn("Email delivery is not configured", terminal())
                if cfg.resend_api_key:
                    self.assertNotIn(cfg.resend_api_key, terminal())

                self._use_provider(provider, settings=cfg)
                with patch("auth.email_service.requests.post") as never_called, _capture_terminal():
                    r = self.client.post(
                        "/api/auth/register/start", json=self._register_payload(f"{label.replace(' ', '')}@gmail.com")
                    )
                never_called.assert_not_called()
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["detail"], EMAIL_NOT_CONFIGURED_MESSAGE)
                self.assertFalse(self.client.get("/api/auth/capabilities").json()["email_delivery_ready"])

        # Production refuses to start without real Resend delivery
        with self.assertRaises(RuntimeError):
            _make_settings(env="production", email_mode="mock", cookie_secure=True).validate_for_startup()

        # Resend is the default mode; mock only exists for automated tests
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TASKPILOT_EMAIL_MODE", None)
            self.assertEqual(load_auth_settings().email_mode, "resend")
        self.assertIsInstance(build_email_provider(_make_settings(env="test", email_mode="mock")), MockEmailProvider)
        ready = build_email_provider(
            _make_settings(env="development", email_mode="resend", resend_api_key=FAKE_RESEND_KEY,
                           resend_from_email="TaskPilot <onboarding@resend.dev>")
        )
        self.assertIsInstance(ready, ResendEmailProvider)
        self._use_provider(ready)
        self.assertTrue(self.client.get("/api/auth/capabilities").json()["email_delivery_ready"])

    # ------------------------------------------------------------------
    # Gmail SMTP provider - smtplib.SMTP is always faked, nothing is sent
    # ------------------------------------------------------------------

    def test_gmail_smtp_delivers_otp_over_starttls_without_logging_secrets(self) -> None:
        from auth.email_service import GmailSMTPEmailProvider, build_email_provider

        provider = build_email_provider(_gmail_settings())
        self.assertIsInstance(provider, GmailSMTPEmailProvider)
        self.assertNotIn(FAKE_APP_PASSWORD, repr(provider))
        self._use_provider(provider)
        fake_smtp, rec = _make_fake_smtp()
        with patch("auth.email_service.smtplib.SMTP", fake_smtp), _capture_terminal() as terminal:
            r = self.client.post("/api/auth/register/start", json=self._register_payload("New.User@Gmail.com"))
            self.assertEqual(r.status_code, 200)

            conn = rec["connections"][0]
            self.assertEqual((conn["host"], conn["port"], conn["timeout"]), ("smtp.gmail.com", 587, 15.0))
            # Encryption is switched on BEFORE the app password is sent
            self.assertEqual(conn["steps"], ["ehlo", "starttls", "ehlo", "login", "send", "quit"])
            ctx = rec["tls_context"]
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(rec["login"], (GMAIL_SENDER, FAKE_APP_PASSWORD))
            self.assertEqual(rec["auth_mechanism"], "PLAIN")  # one explicit mechanism, no hidden retry

            msg = rec["messages"][0]
            self.assertEqual(msg["To"], "New.User@Gmail.com")  # exactly what the user typed
            self.assertEqual(msg["From"], f"TaskPilot <{GMAIL_SENDER}>")
            self.assertEqual(msg["Subject"], "Verify your email to create your TaskPilot account")
            text, html = _mail_parts(msg)
            code = _extract_otp(text)
            self.assertIn(code, html)
            self.assertIn("expires in 10 minutes", text)

            verify = self.client.post(
                "/api/auth/otp/verify",
                json={"email": "new.user@gmail.com", "otp": code, "purpose": "register"},
            )
            self.assertEqual(verify.status_code, 200)
            self.assertEqual(len(rec["messages"]), 2)
            self.assertEqual(rec["messages"][1]["Subject"], "Welcome to TaskPilot")
            self.assertEqual(rec["messages"][1]["To"], "New.User@Gmail.com")

        output = terminal()
        for secret in (code, FAKE_APP_PASSWORD, GMAIL_SENDER, "New.User@Gmail.com", "new.user@gmail.com"):
            self.assertNotIn(secret, output)

        # Same template as Resend, and the user-supplied name is HTML-escaped
        from auth.email_service import build_otp_email
        content = build_otp_email(full_name="<b>Eve</b>", otp_code="111222", purpose="login", ttl_minutes=10)
        self.assertNotIn("<b>Eve</b>", content.html)
        self.assertIn("&lt;b&gt;Eve&lt;/b&gt;", content.html)

    def test_gmail_smtp_failures_return_clear_503_and_never_leak_details(self) -> None:
        from auth.email_service import GmailSMTPEmailProvider

        provider = GmailSMTPEmailProvider(username=GMAIL_SENDER, app_password=FAKE_APP_PASSWORD)
        self._use_provider(provider)
        raw_secret_text = b"5.7.8 Username and Password not accepted for taskpilot.sender@gmail.com"
        cases = [
            ("auth", "login", smtplib.SMTPAuthenticationError(535, raw_secret_text), ["SMTP 535", "App Password"]),
            ("refused", "connect", ConnectionRefusedError(10061, "refused"), ["Could not connect", "smtp.gmail.com:587"]),
            ("dns", "connect", socket.gaierror(11001, "getaddrinfo failed"), ["Could not connect", "gaierror"]),
            ("timeout", "connect", TimeoutError("timed out"), ["timed out after 15.0s"]),
            ("dropped", "starttls", smtplib.SMTPServerDisconnected("closed"), ["closed the connection"]),
            ("dropped at login", "login", smtplib.SMTPServerDisconnected("closed"),
             ["during SMTP login", "credentials were rejected", "GMAIL_APP_PASSWORD"]),
            ("no tls", "starttls", smtplib.SMTPNotSupportedError("no STARTTLS"), ["does not support STARTTLS"]),
            (
                "recipient",
                "send",
                smtplib.SMTPRecipientsRefused({"x@gmail.com": (550, b"5.1.1 x@gmail.com does not exist")}),
                ["refused the recipient address (SMTP [550])"],
            ),
            ("limit", "send", smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded"), ["daily sending limit"]),
            ("partial", None, None, ["refused the recipient address (SMTP [550])"]),
        ]
        for i, (label, raise_on, exc, expected) in enumerate(cases):
            with self.subTest(label):
                email = f"gmailfail{i}@gmail.com"
                refused = {email: (550, b"5.1.1 rejected")} if label == "partial" else None
                fake_smtp, rec = _make_fake_smtp(raise_on=raise_on, exc=exc, refused=refused)
                with patch("auth.email_service.smtplib.SMTP", fake_smtp), patch(
                    "auth.service.generate_numeric_otp", return_value=FIXED_OTP
                ), _capture_terminal() as terminal:
                    r = self.client.post("/api/auth/register/start", json=self._register_payload(email))
                self.assertEqual(r.status_code, 503)
                permanent = label in ("auth", "dropped at login", "no tls", "recipient", "partial")
                self.assertEqual(r.json()["detail"], EMAIL_UNAVAILABLE_MESSAGE if permanent else EMAIL_SEND_FAILED_MESSAGE)
                self.assertEqual(
                    r.headers.get("x-taskpilot-auth-error"), "email_unavailable" if permanent else "email_send_failed"
                )
                self.assertEqual(r.headers.get("retry-after"), "120" if permanent else "30")
                output = terminal()
                for text in expected:
                    self.assertIn(text, output)
                self.assertIn("The email was NOT sent", output)
                for secret in (FIXED_OTP, FAKE_APP_PASSWORD, GMAIL_SENDER, email, "x@gmail.com",
                               "Username and Password", "Daily user"):
                    self.assertNotIn(secret, output)
                    self.assertNotIn(secret, r.text)
                if label in ("dropped", "no tls"):
                    self.assertIsNone(rec["login"], "password must never be sent without TLS")

        # The raw SMTP exception is not chained onto the user-facing error
        fake_smtp, _ = _make_fake_smtp(raise_on="login", exc=smtplib.SMTPAuthenticationError(535, raw_secret_text))
        with patch("auth.email_service.smtplib.SMTP", fake_smtp), _capture_terminal():
            with self.assertRaises(EmailDeliveryError) as ctx:
                provider.send_otp_email(
                    to_email="a@gmail.com", full_name="A", otp_code=FIXED_OTP, purpose="login", ttl_minutes=10
                )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_gmail_smtp_errors_name_the_failing_step_without_temporary_diagnostics(self) -> None:
        from auth.email_service import GmailSMTPEmailProvider

        provider = GmailSMTPEmailProvider(username=GMAIL_SENDER, app_password=FAKE_APP_PASSWORD)
        cases = [
            ("connect", ConnectionRefusedError(10061, "refused"), "Could not connect to Gmail SMTP at smtp.gmail.com:587"),
            ("ehlo", smtplib.SMTPServerDisconnected("closed"), "Gmail SMTP closed the connection unexpectedly."),
            ("starttls", ssl.SSLCertVerificationError("bad cert"), "TLS negotiation with Gmail SMTP failed"),
            ("login", smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected for taskpilot.sender@gmail.com"),
             "Gmail rejected the SMTP login (SMTP 535)"),
            # What Gmail does with rejected credentials if it hangs up mid-login
            ("login", smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
             "Gmail closed the connection during SMTP login"),
            # After a successful login, a disconnect is NOT reported as a credentials problem
            ("send", smtplib.SMTPServerDisconnected("closed"), "Gmail SMTP closed the connection unexpectedly."),
            ("send", smtplib.SMTPDataError(550, b"5.4.5 limit for taskpilot.sender@gmail.com"),
             "Gmail refused the message (SMTP 550)"),
        ]
        for raise_on, exc, expected in cases:
            with self.subTest(f"{raise_on}: {type(exc).__name__}"):
                fake_smtp, _ = _make_fake_smtp(raise_on=raise_on, exc=exc)
                with patch("auth.email_service.smtplib.SMTP", fake_smtp), _capture_terminal() as terminal:
                    with self.assertRaises(EmailDeliveryError):
                        provider.send_otp_email(
                            to_email="someone@gmail.com", full_name="S", otp_code=FIXED_OTP,
                            purpose="login", ttl_minutes=10,
                        )
                output = terminal()
                self.assertIn(expected, output)
                self.assertEqual(output.count("The email was NOT sent."), 1)  # exactly one log line
                self.assertNotIn("DIAGNOSTIC", output)
                if raise_on != "login":
                    self.assertNotIn("credentials", output)
                for secret in (FIXED_OTP, FAKE_APP_PASSWORD, GMAIL_SENDER, "someone@gmail.com",
                               "unexpectedly closed", "bad cert", "limit for", "5.7.8"):
                    self.assertNotIn(secret, output)

    def test_missing_gmail_config_is_a_clear_error_never_a_mock_fallback(self) -> None:
        from auth.email_service import UnconfiguredEmailProvider, build_email_provider

        bad = {
            "no user": dict(gmail_smtp_user=None),
            "placeholder user": dict(gmail_smtp_user="yourgmail@gmail.com"),
            "not an address": dict(gmail_smtp_user="taskpilot"),
            "no password": dict(gmail_app_password=None),
            "placeholder password": dict(gmail_app_password="YOUR_GOOGLE_APP_PASSWORD"),
            "normal gmail password": dict(gmail_app_password="hunter2hunter"),
            "wrong port": dict(gmail_smtp_port=465),
            "invalid port": dict(gmail_smtp_port=0),
        }
        for label, overrides in bad.items():
            with self.subTest(label):
                cfg = _gmail_settings(**overrides)
                cfg.validate_for_startup()  # the rest of TaskPilot keeps running
                with _capture_terminal() as terminal:
                    provider = build_email_provider(cfg)
                self.assertIsInstance(provider, UnconfiguredEmailProvider)
                self.assertIn("Email delivery is not configured", terminal())
                if cfg.gmail_app_password:
                    self.assertNotIn(cfg.gmail_app_password, terminal())

                self._use_provider(provider, settings=cfg)
                fake_smtp, rec = _make_fake_smtp()
                with patch("auth.email_service.smtplib.SMTP", fake_smtp), _capture_terminal():
                    r = self.client.post(
                        "/api/auth/register/start", json=self._register_payload(f"{label.replace(' ', '')}@gmail.com")
                    )
                self.assertEqual(rec["connections"], [])
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["detail"], EMAIL_NOT_CONFIGURED_MESSAGE)
                self.assertFalse(self.client.get("/api/auth/capabilities").json()["email_delivery_ready"])

    def test_email_provider_selection_gmail_resend_and_tests_only_mock(self) -> None:
        from auth.email_service import GmailSMTPEmailProvider, UnconfiguredEmailProvider, build_email_provider

        gmail_env = {
            "TASKPILOT_EMAIL_MODE": "gmail",
            "GMAIL_SMTP_USER": GMAIL_SENDER,
            "GMAIL_APP_PASSWORD": "abcd wxyz abcd wxyz",  # as Google displays it
            "GMAIL_SMTP_HOST": "smtp.gmail.com",
            "GMAIL_SMTP_PORT": "587",
        }
        with patch.dict(os.environ, gmail_env):
            loaded = load_auth_settings()
        self.assertEqual(loaded.email_mode, "gmail")
        self.assertEqual(loaded.gmail_app_password, FAKE_APP_PASSWORD)  # spaces removed
        self.assertEqual(loaded.gmail_smtp_port, 587)
        self.assertNotIn(FAKE_APP_PASSWORD, repr(loaded))
        self.assertIsNone(loaded.email_delivery_problem())

        with patch.dict(os.environ, {"GMAIL_SMTP_PORT": "five-eight-seven"}):
            self.assertIn("GMAIL_SMTP_PORT", _gmail_settings(
                gmail_smtp_port=load_auth_settings().gmail_smtp_port).email_delivery_problem())

        self.assertIsInstance(build_email_provider(_gmail_settings()), GmailSMTPEmailProvider)
        resend_cfg = _make_settings(env="development", email_mode="resend", resend_api_key=FAKE_RESEND_KEY,
                                    resend_from_email="TaskPilot <onboarding@resend.dev>",
                                    gmail_smtp_user=GMAIL_SENDER, gmail_app_password=FAKE_APP_PASSWORD)
        self.assertIsInstance(build_email_provider(resend_cfg), ResendEmailProvider)
        # Gmail mode never uses the Resend key, and vice versa
        gmail_without_resend = _gmail_settings(resend_api_key=None, resend_from_email=None)
        self.assertIsInstance(build_email_provider(gmail_without_resend), GmailSMTPEmailProvider)

        self.assertIsInstance(build_email_provider(_make_settings(env="test", email_mode="mock")), MockEmailProvider)
        with _capture_terminal():
            self.assertIsInstance(
                build_email_provider(_make_settings(env="development", email_mode="mock")), UnconfiguredEmailProvider
            )
        with self.assertRaises(ValueError):
            _make_settings(email_mode="smtp").validate_for_startup()

        # Production accepts Gmail when fully configured, and refuses it when not
        priv = ed25519.Ed25519PrivateKey.generate()
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        prod = dict(env="production", database_url="postgresql://u:p@db.example.com:5432/tp?sslmode=require",
                    jwt_private_key_pem=pem, cookie_secure=True, test_ephemeral_secrets=False, **PRODUCTION_SITE)
        _gmail_settings(**prod).validate_for_startup()
        with self.assertRaises(RuntimeError):
            _gmail_settings(gmail_app_password=None, **prod).validate_for_startup()

    # ── Account switching: the replaced browser session is revoked ────────────
    def _otp_sign_in(self, client: TestClient, email: str, *, register: bool) -> Any:
        self.clock.advance(seconds=self.settings.otp_cooldown_seconds + 1)
        if register:
            start = client.post("/api/auth/register/start", json=self._register_payload(email))
        else:
            start = client.post("/api/auth/otp/request", json={"email": email})
        self.assertEqual(start.status_code, 200)
        code = [m for m in self.email.sent_messages if m.kind == "otp" and m.to_email.lower() == email.lower()][-1]
        return client.post(
            "/api/auth/otp/verify",
            json={"email": email, "otp": code.otp_code, "purpose": "register" if register else "login"},
        )

    def _session_for(self, raw_cookie: str) -> Dict[str, Any]:
        sess = self.repo.get_session_by_token_hash(hash_opaque_token(raw_cookie))
        assert sess is not None
        return sess

    def test_switching_accounts_revokes_only_the_replaced_browser_session(self) -> None:
        cookie = self.settings.cookie_name
        browser, other_device = self.client, TestClient(main.app)

        self.assertEqual(self._otp_sign_in(browser, "first@example.com", register=True).status_code, 200)
        a_browser = browser.cookies.get(cookie)
        self.assertEqual(self._otp_sign_in(other_device, "first@example.com", register=False).status_code, 200)
        a_other_device = other_device.cookies.get(cookie)

        # Create Account B in the same browser: B is signed in, A's browser session is revoked
        self.assertEqual(self._otp_sign_in(browser, "second@example.com", register=True).status_code, 200)
        b_browser = browser.cookies.get(cookie)
        me = browser.get("/api/auth/me").json()["user"]
        self.assertEqual(me["email"], "second@example.com")
        user_a = self.repo.get_user_by_email("first@example.com")
        self.assertNotEqual(me["id"], str(user_a["id"]))  # separate account record
        self.assertIsNotNone(self._session_for(a_browser)["revoked_at"])
        # ...but A on the other device is untouched
        self.assertIsNone(self._session_for(a_other_device)["revoked_at"])
        self.assertEqual(other_device.get("/api/auth/me").json()["user"]["email"], "first@example.com")
        # The old cookie can no longer be used anywhere
        stale = TestClient(main.app)
        stale.cookies.set(cookie, a_browser)
        self.assertEqual(stale.get("/api/auth/me").status_code, 401)

        # Sign In back to A in the same browser: B's browser session is revoked
        self.assertEqual(self._otp_sign_in(browser, "first@example.com", register=False).status_code, 200)
        self.assertEqual(browser.get("/api/auth/me").json()["user"]["email"], "first@example.com")
        self.assertIsNotNone(self._session_for(b_browser)["revoked_at"])
        self.assertIsNone(self._session_for(a_other_device)["revoked_at"])

        # A failed verification does not revoke the current session
        current = browser.cookies.get(cookie)
        self.clock.advance(seconds=self.settings.otp_cooldown_seconds + 1)
        browser.post("/api/auth/otp/request", json={"email": "second@example.com"})
        bad = browser.post("/api/auth/otp/verify", json={"email": "second@example.com", "otp": "000000", "purpose": "login"})
        self.assertEqual(bad.status_code, 401)
        self.assertIsNone(self._session_for(current)["revoked_at"])
        self.assertEqual(browser.get("/api/auth/me").json()["user"]["email"], "first@example.com")

        # Audit trail records the replacement (no token values stored)
        with self.repo._tx() as conn:
            rows = conn.execute(
                "SELECT metadata_json FROM auth_audit_events WHERE event_type='session_replaced'"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        for (meta,) in rows:
            self.assertNotIn(a_browser, meta)
            self.assertNotIn(b_browser, meta)

    def test_google_sign_in_also_revokes_the_replaced_browser_session(self) -> None:
        cookie = self.settings.cookie_name
        self.assertEqual(self._otp_sign_in(self.client, "first@example.com", register=True).status_code, 200)
        otp_session = self.client.cookies.get(cookie)

        # New Google user: consent screen -> complete-registration replaces the OTP session
        self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        state = self.client.cookies.get("tp_oauth_tx")
        cb = self.client.get(f"/api/auth/google/callback?code=ok-code&state={state}", follow_redirects=False)
        token = cb.headers["location"].split("onboarding_token=", 1)[1]
        done = self.client.post(
            "/api/auth/google/complete-registration",
            json={"onboarding_token": token, "accepted_terms": True, "accepted_privacy": True},
        )
        self.assertEqual(done.status_code, 200)
        google_session = self.client.cookies.get(cookie)
        self.assertEqual(self.client.get("/api/auth/me").json()["user"]["email"].lower(), "alice@example.com")
        self.assertIsNotNone(self._session_for(otp_session)["revoked_at"])

        # Existing Google user signing in again: the callback replaces the previous session
        self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        state2 = self.client.cookies.get("tp_oauth_tx")
        cb2 = self.client.get(f"/api/auth/google/callback?code=ok-code&state={state2}", follow_redirects=False)
        self.assertEqual(cb2.status_code, 302)
        self.assertTrue(cb2.headers["location"].endswith("/"))
        self.assertNotEqual(self.client.cookies.get(cookie), google_session)
        self.assertIsNotNone(self._session_for(google_session)["revoked_at"])
        self.assertEqual(self.client.get("/api/auth/me").json()["user"]["email"].lower(), "alice@example.com")

    def test_previous_session_cleanup_failure_never_blocks_sign_in(self) -> None:
        self.assertEqual(self._otp_sign_in(self.client, "first@example.com", register=True).status_code, 200)
        with patch.object(self.svc, "revoke_replaced_web_session", side_effect=RuntimeError("db hiccup secret-ish")), \
                _capture_terminal() as terminal:
            r = self._otp_sign_in(self.client, "second@example.com", register=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").json()["user"]["email"], "second@example.com")
        output = terminal()
        self.assertIn("Could not revoke the previous web session (RuntimeError).", output)
        self.assertNotIn("secret-ish", output)

    # ── Persistent local auth database (outside the repository) ──────────────
    def test_local_auth_database_is_persistent_and_outside_the_repository(self) -> None:
        import tempfile
        from pathlib import Path

        from auth.config import REPO_ROOT, default_auth_sqlite_path

        # Automated tests stay in memory; an explicit ":memory:" is honoured
        self.assertEqual(_make_settings().resolve_sqlite_auth_path(), ":memory:")
        self.assertEqual(_make_settings(env="development", sqlite_auth_db_path=":memory:").resolve_sqlite_auth_path(),
                         ":memory:")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            # Default (development, no DATABASE_URL): %LOCALAPPDATA%\TaskPilot\auth\taskpilot_auth.sqlite3
            path = Path(_make_settings(env="development").resolve_sqlite_auth_path())
            self.assertEqual(path, (Path(tmp) / "TaskPilot" / "auth" / "taskpilot_auth.sqlite3").resolve())
            self.assertEqual(path, default_auth_sqlite_path().resolve())
            with self.assertRaises(ValueError):
                path.relative_to(REPO_ROOT.resolve())

            # Accounts survive a restart (a new repository on the same file)
            first = SQLiteAuthRepository(str(path))
            first.apply_migrations()
            first.create_user_with_identity(
                email="Keep@Example.com", email_normalized="keep@example.com", full_name="Keep Me",
                phone_number=None, avatar_url=None, terms_version="v1", privacy_version="v1",
                provider="email_otp", provider_subject="keep@example.com", email_verified=True,
                now=self.clock(),
            )
            first.close()
            second = SQLiteAuthRepository(str(path))
            second.apply_migrations()  # idempotent on an existing database
            self.assertEqual(second.get_user_by_email("keep@example.com")["full_name"], "Keep Me")
            second.close()

        # A path inside the repository is refused (account data must never be committable)
        for inside in (REPO_ROOT / "backend" / "auth.sqlite3", REPO_ROOT / "taskpilot_auth.sqlite3"):
            with self.subTest(str(inside.name)):
                with self.assertRaises(RuntimeError):
                    _make_settings(env="development", sqlite_auth_db_path=str(inside)).resolve_sqlite_auth_path()

    def test_forwarded_for_spoofing_cannot_bypass_ip_rate_limit(self) -> None:
        # 1. Pure resolution rules
        self.assertEqual(resolve_client_ip("6.6.6.6", "10.0.0.1", 0), "10.0.0.1")
        self.assertEqual(resolve_client_ip(None, "10.0.0.1", 1), "10.0.0.1")
        self.assertEqual(resolve_client_ip("6.6.6.6, 203.0.113.7", "10.0.0.1", 1), "203.0.113.7")
        self.assertEqual(resolve_client_ip("6.6.6.6, 203.0.113.7, 10.1.1.1", "10.0.0.1", 2), "203.0.113.7")
        self.assertEqual(resolve_client_ip("203.0.113.7", "10.0.0.1", 2), "10.0.0.1")
        self.assertEqual(resolve_client_ip(" , ", "10.0.0.1", 1), "10.0.0.1")

        # 2. Default (0 trusted hops): a different forged X-Forwarded-For on every
        #    request must NOT create new rate-limit buckets.
        for i in range(15):
            r = self.client.post(
                "/api/auth/otp/request",
                json={"email": f"spoof{i}@example.com"},
                headers={"X-Forwarded-For": f"198.51.100.{i}"},
            )
            self.assertEqual(r.status_code, 200)
        blocked = self.client.post(
            "/api/auth/otp/request",
            json={"email": "spoof15@example.com"},
            headers={"X-Forwarded-For": "198.51.100.200"},
        )
        self.assertEqual(blocked.status_code, 429)

        # 3. One trusted proxy: forged leftmost entries are ignored; only the
        #    proxy-appended (rightmost) client address is used.
        repo2 = SQLiteAuthRepository(":memory:")
        repo2.apply_migrations()
        svc2 = AuthService(
            settings=_make_settings(trusted_proxy_hops=1),
            repo=repo2,
            email_provider=MockEmailProvider(),
            key_manager=self.key_manager,
            google_verifier=self.google_verifier,
            now_fn=self.clock,
        )
        set_auth_service_for_testing(svc2)
        try:
            for i in range(15):
                r = self.client.post(
                    "/api/auth/otp/request",
                    json={"email": f"proxied{i}@example.com"},
                    headers={"X-Forwarded-For": f"198.51.100.{i}, 203.0.113.7"},
                )
                self.assertEqual(r.status_code, 200)
            blocked2 = self.client.post(
                "/api/auth/otp/request",
                json={"email": "proxied15@example.com"},
                headers={"X-Forwarded-For": "198.51.100.250, 203.0.113.7"},
            )
            self.assertEqual(blocked2.status_code, 429)
            # A genuinely different client (different proxy-recorded IP) is unaffected
            other = self.client.post(
                "/api/auth/otp/request",
                json={"email": "otherclient@example.com"},
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
            self.assertEqual(other.status_code, 200)
        finally:
            set_auth_service_for_testing(self.svc)
            repo2.close()


if __name__ == "__main__":
    unittest.main()

