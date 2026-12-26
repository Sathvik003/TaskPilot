"""
Production authentication repair: OTP delivery failures, cookie deletion, Google callback
diagnostics. Synthetic data only: in-memory SQLite, fake email providers, no network.

  * A failed send leaves the user's previous code valid and does not use up the normal
    OTP allowance; failed sends are capped in their own buckets (cooldown, per address,
    per network) so a rejecting provider cannot be hammered.
  * Permanent provider errors (rejected key/sender/recipient, not configured) are told
    apart from transient ones, with a machine-readable header for the web app.
  * Anti-enumeration: every OTP request makes exactly one delivery attempt to the address
    (a notice instead of a code when no code is due), so success and failure never depend
    on whether an account exists.
  * Session and OAuth cookies are deleted with the attributes they were set with.
  * Failed Google callbacks are logged with a reason, never with codes, state or tokens.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, List
from unittest.mock import patch

os.environ.setdefault("TASKPILOT_ENV", "test")

import requests
from fastapi.responses import Response
from fastapi.testclient import TestClient

import main
from auth import routes as auth_routes
from auth.crypto import EdDSAKeyManager
from auth.db import SQLiteAuthRepository
from auth.dependencies import set_auth_service_for_testing
from auth.email_service import (
    EMAIL_SEND_FAILED_MESSAGE,
    EMAIL_UNAVAILABLE_MESSAGE,
    EmailDeliveryError,
    MockEmailProvider,
    build_account_notice_email,
)
from auth.google_oidc import DefaultGoogleOIDCVerifier, GoogleOAuthError, VerifiedGoogleClaims
from auth.service import AuthService
from test_auth_phase1b import _capture_terminal, _FakeGoogleVerifier, _make_settings, _MutableClock


class _FailingProvider:
    """Every send fails with the given kind of error and is counted."""

    def __init__(self, *, permanent: bool) -> None:
        self.permanent = permanent
        self.attempts: List[str] = []

    def _fail(self, kind: str) -> None:
        self.attempts.append(kind)
        message = EMAIL_UNAVAILABLE_MESSAGE if self.permanent else EMAIL_SEND_FAILED_MESSAGE
        raise EmailDeliveryError(message, permanent=self.permanent)

    def send_otp_email(self, **_: Any) -> None:
        self._fail("otp")

    def send_welcome_email(self, **_: Any) -> None:
        self._fail("welcome")

    def send_account_notice_email(self, **_: Any) -> None:
        self._fail("notice")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _MutableClock(datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc))
        self.repo = SQLiteAuthRepository(":memory:")
        self.repo.apply_migrations()
        self.email = MockEmailProvider()
        self.settings = _make_settings()
        claims = VerifiedGoogleClaims(
            sub="google-sub-1", email="g@example.com", email_normalized="g@example.com",
            email_verified=True, full_name="G", avatar_url=None,
        )
        self.svc = AuthService(
            settings=self.settings,
            repo=self.repo,
            email_provider=self.email,
            key_manager=EdDSAKeyManager(self.settings),
            google_verifier=_FakeGoogleVerifier(claims),
            now_fn=self.clock,
        )
        set_auth_service_for_testing(self.svc)
        self.client = TestClient(main.app)
        # No test may reach a real email service.
        guard = patch("auth.email_service.requests.post", side_effect=requests.ConnectionError("blocked"))
        guard.start()
        self.addCleanup(guard.stop)

    def tearDown(self) -> None:
        set_auth_service_for_testing(None)
        self.repo.close()

    # helpers
    def _register(self, email: str) -> None:
        r = self.client.post("/api/auth/register/start", json=self._payload(email))
        self.assertEqual(r.status_code, 200, r.text)
        code = self.email.sent_messages[-1].otp_code
        r = self.client.post("/api/auth/otp/verify", json={"email": email, "otp": code, "purpose": "register"})
        self.assertEqual(r.status_code, 200, r.text)
        self.client.cookies.clear()

    @staticmethod
    def _payload(email: str) -> dict:
        return {
            "full_name": "Test User",
            "email": email,
            "phone_number": None,
            "accepted_terms": True,
            "accepted_privacy": True,
            "terms_version": "2026-12-01",
            "privacy_version": "2026-12-01",
        }

    def _normal_count(self, email: str) -> int:
        return self.repo.count_rate_events_since(
            bucket_key=f"otp_email:{email}", since=self.clock() - timedelta(hours=2)
        )


class FailedDeliveryTests(_Base):
    def test_failed_send_keeps_the_previous_code_and_the_normal_allowance(self) -> None:
        self._register("member@example.com")
        self.clock.advance(seconds=61)
        r = self.client.post("/api/auth/otp/request", json={"email": "member@example.com"})
        self.assertEqual(r.status_code, 200)
        code_a = self.email.sent_messages[-1].otp_code
        sent_before = self._normal_count("member@example.com")

        failing = _FailingProvider(permanent=False)
        self.svc.email_provider = failing
        self.clock.advance(seconds=61)
        r = self.client.post("/api/auth/otp/request", json={"email": "member@example.com"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(failing.attempts, ["otp"])
        self.assertEqual(self._normal_count("member@example.com"), sent_before)  # allowance untouched

        # The code the user already has still works.
        r = self.client.post(
            "/api/auth/otp/verify", json={"email": "member@example.com", "otp": code_a, "purpose": "login"}
        )
        self.assertEqual(r.status_code, 200, r.text)

    def test_retry_after_a_failure_is_not_blocked_by_the_normal_cooldown(self) -> None:
        self.svc.email_provider = _FailingProvider(permanent=False)
        self.assertEqual(self.client.post("/api/auth/register/start", json=self._payload("new@example.com")).status_code, 503)
        self.svc.email_provider = self.email
        self.clock.advance(seconds=16)  # past the short failed-send pause, well inside 60 s
        r = self.client.post("/api/auth/register/start", json=self._payload("new@example.com"))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.email.sent_messages[-1].kind, "otp")

    def test_failed_sends_are_capped(self) -> None:
        failing = _FailingProvider(permanent=False)
        self.svc.email_provider = failing
        # Short pause between failed attempts for the same address.
        self.assertEqual(self.client.post("/api/auth/otp/request", json={"email": "a@example.com"}).status_code, 503)
        quick = self.client.post("/api/auth/otp/request", json={"email": "a@example.com"})
        self.assertEqual(quick.status_code, 429)
        self.assertLessEqual(int(quick.headers["retry-after"]), 16)
        # Per address: at most the hourly limit of failed attempts.
        limit = self.settings.otp_hourly_email_limit
        for _ in range(limit - 1):
            self.clock.advance(seconds=16)
            self.assertEqual(self.client.post("/api/auth/otp/request", json={"email": "a@example.com"}).status_code, 503)
        self.clock.advance(seconds=16)
        capped = self.client.post("/api/auth/otp/request", json={"email": "a@example.com"})
        self.assertEqual(capped.status_code, 429)
        self.assertIn("Google", capped.json()["detail"])
        self.assertEqual(len(failing.attempts), limit)  # the provider was not called again

        # Per network: at most the IP window limit of failed attempts across addresses.
        self.clock.advance(hours=2)
        failing.attempts.clear()
        ip_limit = self.settings.otp_ip_window_limit
        for i in range(ip_limit):
            r = self.client.post("/api/auth/otp/request", json={"email": f"user{i}@example.com"})
            self.assertEqual(r.status_code, 503)
        blocked = self.client.post("/api/auth/otp/request", json={"email": "another@example.com"})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Google", blocked.json()["detail"])
        self.assertEqual(len(failing.attempts), ip_limit)

    def test_normal_limits_still_apply_to_successful_sends(self) -> None:
        r1 = self.client.post("/api/auth/otp/request", json={"email": "b@example.com"})
        r2 = self.client.post("/api/auth/otp/request", json={"email": "b@example.com"})
        self.assertEqual((r1.status_code, r2.status_code), (200, 429))

    def test_permanent_and_transient_errors_are_distinguished(self) -> None:
        for permanent, header, retry, detail in (
            (True, "email_unavailable", "120", EMAIL_UNAVAILABLE_MESSAGE),
            (False, "email_send_failed", "30", EMAIL_SEND_FAILED_MESSAGE),
        ):
            with self.subTest(permanent=permanent):
                self.svc.email_provider = _FailingProvider(permanent=permanent)
                self.clock.advance(hours=2)
                r = self.client.post("/api/auth/register/start", json=self._payload(f"p{permanent}@example.com"))
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["detail"], detail)
                self.assertEqual(r.headers["x-taskpilot-auth-error"], header)
                self.assertEqual(r.headers["retry-after"], retry)

    def test_failure_is_audited_without_address_or_code(self) -> None:
        self.svc.email_provider = _FailingProvider(permanent=True)
        self.client.post("/api/auth/register/start", json=self._payload("audit@example.com"))
        rows = self.repo._conn.execute(  # noqa: SLF001 - test-only inspection
            "SELECT event_type, metadata_json FROM auth_audit_events WHERE event_type = 'otp_delivery_failed'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("audit@example.com", str(tuple(rows[0])))


class AntiEnumerationTests(_Base):
    def test_existing_and_new_addresses_get_identical_answers(self) -> None:
        self._register("taken@example.com")
        self.clock.advance(hours=2)

        # Working provider: identical 200; the existing account gets a notice, never a code.
        before = len(self.email.sent_messages)
        r_taken = self.client.post("/api/auth/register/start", json=self._payload("taken@example.com"))
        r_new = self.client.post("/api/auth/register/start", json=self._payload("fresh@example.com"))
        self.assertEqual((r_taken.status_code, r_taken.json()), (r_new.status_code, r_new.json()))
        kinds = [(m.to_email, m.kind, m.otp_code is None) for m in self.email.sent_messages[before:]]
        self.assertEqual(kinds[0], ("taken@example.com", "notice", True))
        self.assertEqual(kinds[1][:2], ("fresh@example.com", "otp"))

        # Failing provider: identical 503 (status, body and headers).
        self.clock.advance(hours=2)
        self.svc.email_provider = _FailingProvider(permanent=True)
        f_taken = self.client.post("/api/auth/register/start", json=self._payload("taken@example.com"))
        f_new = self.client.post("/api/auth/register/start", json=self._payload("other@example.com"))
        self.assertEqual(f_taken.status_code, 503)
        self.assertEqual((f_taken.status_code, f_taken.json()), (f_new.status_code, f_new.json()))
        for h in ("x-taskpilot-auth-error", "retry-after"):
            self.assertEqual(f_taken.headers[h], f_new.headers[h])

        # Login: unknown vs known address behave the same way.
        self.clock.advance(seconds=16)
        f_known = self.client.post("/api/auth/otp/request", json={"email": "taken@example.com"})
        f_unknown = self.client.post("/api/auth/otp/request", json={"email": "nobody@example.com"})
        self.assertEqual((f_known.status_code, f_known.json()), (f_unknown.status_code, f_unknown.json()))

    def test_notice_emails_contain_no_code(self) -> None:
        for kind in ("register_existing", "login_unknown"):
            content = build_account_notice_email(kind=kind)
            self.assertNotRegex(content.text, r"\b\d{6}\b")
            self.assertIn("ignore this email", content.text)


class CookieDeletionTests(unittest.TestCase):
    def _settings(self, **overrides: Any):
        base = dict(cookie_secure=True, cookie_name="__Host-tp_web_session", cookie_samesite="lax", cookie_domain=None)
        base.update(overrides)
        return _make_settings(**base)

    def _cookie_headers(self, resp: Response) -> List[str]:
        return [v.decode("latin-1") for k, v in resp.raw_headers if k.decode("latin-1").lower() == "set-cookie"]

    def test_session_cookie_is_deleted_with_its_original_attributes(self) -> None:
        svc = type("Svc", (), {"settings": self._settings()})()
        set_resp, del_resp = Response(), Response()
        auth_routes._set_web_session_cookie(set_resp, svc, "synthetic-cookie-value")  # noqa: SLF001
        auth_routes._clear_web_session_cookie(del_resp, svc)  # noqa: SLF001
        (set_header,), (del_header,) = self._cookie_headers(set_resp), self._cookie_headers(del_resp)
        self.assertTrue(del_header.startswith("__Host-tp_web_session="))
        self.assertIn("Max-Age=0", del_header)
        for attr in ("Secure", "HttpOnly", "Path=/", "SameSite=lax"):
            self.assertIn(attr, set_header)
            self.assertIn(attr, del_header, f"deletion lacks {attr}: browsers would ignore it")
        self.assertNotIn("Domain=", del_header)  # __Host- cookies must not carry a Domain

    def test_oauth_cookie_is_deleted_with_its_original_attributes(self) -> None:
        svc = type("Svc", (), {"settings": self._settings()})()
        resp = Response()
        auth_routes._clear_oauth_tx_cookie(resp, svc)  # noqa: SLF001
        (header,) = self._cookie_headers(resp)
        self.assertTrue(header.startswith("tp_oauth_tx="))
        for attr in ("Max-Age=0", "Secure", "HttpOnly", "Path=/api/auth/google", "SameSite=lax"):
            self.assertIn(attr, header)

    def test_local_http_development_still_works(self) -> None:
        svc = type("Svc", (), {"settings": self._settings(cookie_secure=False, cookie_name="tp_web_session")})()
        resp = Response()
        auth_routes._clear_web_session_cookie(resp, svc)  # noqa: SLF001
        (header,) = self._cookie_headers(resp)
        self.assertNotIn("Secure", header)
        self.assertIn("Max-Age=0", header)


class GoogleDiagnosticsTests(_Base):
    SECRET_CODE = "4/0AXsyntheticAuthCode-DO-NOT-LOG"
    SECRET_STATE = "synthetic-state-DO-NOT-LOG-1234567890"

    def test_failed_web_callback_is_logged_without_secrets(self) -> None:
        self.client.cookies.set("tp_oauth_tx", self.SECRET_STATE, path="/api/auth/google")
        with _capture_terminal() as terminal:
            r = self.client.get(
                "/api/auth/google/callback",
                params={"code": self.SECRET_CODE, "state": self.SECRET_STATE},
                follow_redirects=False,
            )
        self.assertEqual(r.status_code, 302)
        self.assertIn("auth_error=google_failed", r.headers["location"])
        # Server-side log lines only (the test client's own httpx request log is not ours).
        out = "\n".join(line for line in terminal().splitlines() if line.startswith("taskpilot"))
        self.assertIn("Google sign-in callback failed: reason=AuthenticationFailedError", out)
        for secret in (self.SECRET_CODE, self.SECRET_STATE):
            self.assertNotIn(secret, out)
            self.assertNotIn(secret, r.headers["location"])

    def test_provider_error_code_is_logged_only_when_it_looks_like_a_code(self) -> None:
        self.client.cookies.set("tp_oauth_tx", self.SECRET_STATE, path="/api/auth/google")
        with _capture_terminal() as terminal:
            self.client.get("/api/auth/google/callback", params={"error": "access_denied"}, follow_redirects=False)
            self.client.get(
                "/api/auth/google/callback", params={"error": "<script>evil@example.com</script>"}, follow_redirects=False
            )
        out = terminal()
        self.assertIn("reason=provider_error flow=web detail=access_denied", out)
        self.assertIn("detail=(unrecognised)", out)
        self.assertNotIn("evil@example.com", out)

    def test_id_token_errors_never_quote_the_token_and_allow_small_skew(self) -> None:
        settings = _make_settings(google_client_id="cid.apps.googleusercontent.com", google_client_secret="s",
                                  google_redirect_uri="https://web.example/api/auth/google/callback")
        verifier = DefaultGoogleOIDCVerifier(settings)
        seen = {}

        class _Raises:
            def verify_oauth2_token(self, token, req, audience, clock_skew_in_seconds=0):
                seen["skew"] = clock_skew_in_seconds
                raise ValueError(f"Wrong number of segments in token: b'{token}'")

        token = "eyJhbGciOiJSUzI1NiJ9.SYNTHETIC-PAYLOAD.SIG"
        with self.assertRaises(GoogleOAuthError) as ctx:
            verifier.verify_raw_id_token(token, expected_nonce="n", id_token_module=_Raises(), transport_request=object())
        self.assertNotIn("SYNTHETIC-PAYLOAD", str(ctx.exception))
        self.assertIn("malformed_token", str(ctx.exception))
        self.assertEqual(seen["skew"], 10)



class AccessLogRedactionTests(unittest.TestCase):
    def _format(self, path: str) -> str:
        import logging
        from security_headers import AuthQueryRedactingFilter

        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                   '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", path, "1.1", 302), None)
        AuthQueryRedactingFilter().filter(record)
        return record.getMessage()

    def test_oauth_callback_query_is_redacted(self) -> None:
        line = self._format("/api/auth/google/callback?code=4/0AXsecret&state=abc123")
        self.assertIn("/api/auth/google/callback?[redacted]", line)
        self.assertNotIn("4/0AXsecret", line)
        self.assertNotIn("abc123", line)

    def test_other_paths_are_unchanged(self) -> None:
        self.assertIn("/api/cloud/jobs?kind=converter", self._format("/api/cloud/jobs?kind=converter"))
        self.assertIn("/api/auth/me", self._format("/api/auth/me"))

    def test_installed_once_on_the_uvicorn_access_logger(self) -> None:
        import logging
        from security_headers import AuthQueryRedactingFilter, install_access_log_redaction

        install_access_log_redaction()
        install_access_log_redaction()
        filters = [f for f in logging.getLogger("uvicorn.access").filters if isinstance(f, AuthQueryRedactingFilter)]
        self.assertEqual(len(filters), 1)


if __name__ == "__main__":
    unittest.main()
