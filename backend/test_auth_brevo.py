"""
TaskPilot: Brevo email provider (TASKPILOT_EMAIL_MODE=brevo) - offline test suite
--------------------------------------------------------------------------------
Every HTTP call is faked: requests.post is patched for the whole test, and anything
that slips past a test's own fake is recorded and fails the test. No email is sent,
no real API key is used, and no Brevo endpoint is contacted.

Validates:
- OTP, welcome and account-notice emails are posted to Brevo's HTTPS API with the
  documented payload (sender, to, subject, htmlContent, textContent) and api-key header
- redirects are never followed (the api-key header stays on api.brevo.com)
- failures map to permanent (configuration/account) or temporary (retry) errors and
  surface as the existing 503 messages, never as a fake "sent"
- API keys, OTP codes, recipient/sender addresses and Brevo error messages never reach
  logs, stdout/stderr or HTTP responses
- configuration validation, environment loading, provider selection and production checks
- the Resend and Gmail providers are unchanged by the new mode
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main  # noqa: E402
from auth.config import AuthSettings, load_auth_settings  # noqa: E402
from auth.crypto import EdDSAKeyManager  # noqa: E402
from auth.db import SQLiteAuthRepository  # noqa: E402
from auth.dependencies import set_auth_service_for_testing  # noqa: E402
from auth.email_service import (  # noqa: E402
    EMAIL_NOT_CONFIGURED_MESSAGE,
    EMAIL_SEND_FAILED_MESSAGE,
    EMAIL_UNAVAILABLE_MESSAGE,
    BrevoEmailProvider,
    EmailDeliveryError,
    GmailSMTPEmailProvider,
    MockEmailProvider,
    ResendEmailProvider,
    UnconfiguredEmailProvider,
    build_email_provider,
)
from auth.google_oidc import VerifiedGoogleClaims  # noqa: E402
from auth.service import AuthService  # noqa: E402

# Helpers only (no TestCase classes), so the Phase 1B suite is not collected twice.
from test_auth_phase1b import (  # noqa: E402
    FAKE_RESEND_KEY,
    _capture_terminal,
    _extract_otp,
    _FakeGoogleVerifier,
    _gmail_settings,
    _make_settings,
    _MutableClock,
)

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
FAKE_BREVO_KEY = "xkeysib-unit-test-fake-key-not-real-0000000000000000"
BREVO_SENDER = "taskpilot.sender@gmail.com"


class _FakeBrevoResponse:
    def __init__(self, status_code: int, body: Any = None, headers: Dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self) -> Any:
        if self._body is None or isinstance(self._body, Exception):
            raise self._body or ValueError("no body")
        return self._body


def _brevo_settings(**overrides: Any) -> AuthSettings:
    data: Dict[str, Any] = {
        "env": "development",
        "email_mode": "brevo",
        "brevo_api_key": FAKE_BREVO_KEY,
        "brevo_sender_email": BREVO_SENDER,
        "brevo_sender_name": "TaskPilot",
    }
    data.update(overrides)
    return _make_settings(**data)


def _brevo_provider() -> BrevoEmailProvider:
    provider = build_email_provider(_brevo_settings())
    assert isinstance(provider, BrevoEmailProvider)
    return provider


def _register_payload(email: str) -> Dict[str, Any]:
    return {"full_name": "Brevo User", "email": email, "accepted_terms": True, "accepted_privacy": True}


class BrevoEmailProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _MutableClock(datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc))
        self.settings = _make_settings()
        self.key_manager = EdDSAKeyManager(self.settings)
        self.google_verifier = _FakeGoogleVerifier(
            VerifiedGoogleClaims(
                sub="google-sub-brevo",
                email="Brevo@Example.com",
                email_normalized="brevo@example.com",
                email_verified=True,
                full_name="Brevo Example",
                avatar_url=None,
            )
        )
        self.client = TestClient(main.app)

        # Safety net: no test may reach a real email API or SMTP server.
        self.real_network_calls: List[str] = []

        def _blocked_post(url: str, **kwargs: Any) -> Any:
            self.real_network_calls.append(url)
            raise requests.ConnectionError("Blocked: tests must not call a real email API")

        def _blocked_smtp(host: str, *args: Any, **kwargs: Any) -> Any:
            self.real_network_calls.append(f"smtp://{host}")
            raise ConnectionRefusedError("Blocked: tests must not open real SMTP connections")

        for target, fake in (
            ("auth.email_service.requests.post", _blocked_post),
            ("auth.email_service.smtplib.SMTP", _blocked_smtp),
        ):
            guard = patch(target, side_effect=fake)
            guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self) -> None:
        set_auth_service_for_testing(None)
        self.assertEqual(self.real_network_calls, [], "a test tried to reach a real email service")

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

    # ------------------------------------------------------------------
    # Successful delivery
    # ------------------------------------------------------------------

    def test_registration_otp_and_welcome_are_posted_to_brevo_without_logging_secrets(self) -> None:
        self._use_provider(_brevo_provider())
        email = "New.User@Gmail.com"
        with patch("auth.email_service.requests.post") as post, _capture_terminal() as terminal:
            post.return_value = _FakeBrevoResponse(201, {"messageId": "<id-1@smtp-relay.mailin.fr>"})
            r = self.client.post("/api/auth/register/start", json=_register_payload(email))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(post.call_count, 1)
            call = post.call_args
            self.assertEqual(call.args[0], BREVO_URL)
            headers = call.kwargs["headers"]
            self.assertEqual(headers["api-key"], FAKE_BREVO_KEY)
            self.assertEqual(headers["content-type"], "application/json")
            self.assertEqual(headers["accept"], "application/json")
            self.assertNotIn("Authorization", headers)
            self.assertIs(call.kwargs["allow_redirects"], False)
            self.assertGreater(call.kwargs["timeout"], 0)
            sent = call.kwargs["json"]
            self.assertEqual(sent["sender"], {"name": "TaskPilot", "email": BREVO_SENDER})
            self.assertEqual(sent["to"], [{"email": email}])  # exactly what the user typed
            self.assertIn("Verify your email", sent["subject"])
            code = _extract_otp(sent["textContent"])
            self.assertIn(code, sent["htmlContent"])
            self.assertIn("expires in 10 minutes", sent["textContent"])
            self.assertEqual(set(sent), {"sender", "to", "subject", "htmlContent", "textContent"})

            # The delivered code really verifies, and the welcome email goes to the same address
            verify = self.client.post(
                "/api/auth/otp/verify", json={"email": email.lower(), "otp": code, "purpose": "register"}
            )
            self.assertEqual(verify.status_code, 200)
            self.assertEqual(post.call_count, 2)
            welcome = post.call_args.kwargs["json"]
            self.assertEqual(welcome["subject"], "Welcome to TaskPilot")
            self.assertEqual(welcome["to"], [{"email": email}])

        output = terminal()
        for secret in (code, FAKE_BREVO_KEY, email, email.lower(), BREVO_SENDER):
            self.assertNotIn(secret, output)
            self.assertNotIn(secret, r.text)

    def test_any_2xx_is_success_and_login_otp_keeps_anti_enumeration(self) -> None:
        provider = _brevo_provider()
        for status in (200, 201, 202):
            with self.subTest(status=status), patch(
                "auth.email_service.requests.post", return_value=_FakeBrevoResponse(status, {})
            ):
                provider.send_account_notice_email(to_email="someone@example.com", kind="no_account")

        svc = self._use_provider(provider)
        captured: List[Dict[str, Any]] = []

        def ok(url: str, **kwargs: Any) -> Any:
            captured.append(kwargs["json"])
            return _FakeBrevoResponse(201, {"messageId": "x"})

        with patch("auth.email_service.requests.post", side_effect=ok):
            self.client.post("/api/auth/register/start", json=_register_payload("member@gmail.com"))
            code = _extract_otp(captured[-1]["textContent"])
            self.client.post(
                "/api/auth/otp/verify", json={"email": "member@gmail.com", "otp": code, "purpose": "register"}
            )
        self.client.cookies.clear()
        self.clock.advance(seconds=61)

        # Known and unknown addresses get identical responses, with Brevo working...
        with patch("auth.email_service.requests.post", side_effect=ok) as post, _capture_terminal() as terminal:
            known = self.client.post("/api/auth/otp/request", json={"email": "member@gmail.com"})
            unknown = self.client.post("/api/auth/otp/request", json={"email": "nobody@gmail.com"})
        self.assertEqual(post.call_count, 2)
        self.assertEqual((known.status_code, known.json()), (unknown.status_code, unknown.json()))
        self.assertEqual(known.status_code, 200)
        login_code = _extract_otp(captured[-2]["textContent"])
        self.assertNotIn(login_code, terminal())
        verify = self.client.post(
            "/api/auth/otp/verify", json={"email": "member@gmail.com", "otp": login_code, "purpose": "login"}
        )
        self.assertEqual(verify.status_code, 200)
        self.client.cookies.clear()

        # ...and with Brevo failing: both get the identical 503, never a fake "sent".
        self.clock.advance(seconds=61)
        with patch("auth.email_service.requests.post", return_value=_FakeBrevoResponse(500, {})):
            bad_known = self.client.post("/api/auth/otp/request", json={"email": "member@gmail.com"})
            bad_unknown = self.client.post("/api/auth/otp/request", json={"email": "nobody@gmail.com"})
        self.assertEqual(bad_known.status_code, 503)
        self.assertEqual((bad_known.status_code, bad_known.json()), (bad_unknown.status_code, bad_unknown.json()))
        self.assertIsNotNone(svc)

    # ------------------------------------------------------------------
    # Failure mapping
    # ------------------------------------------------------------------

    def test_brevo_failures_map_to_permanent_or_temporary_errors_and_never_leak(self) -> None:
        leaky_message = f"Sender {BREVO_SENDER} is not valid for recipient victim@example.com"
        cases = [
            # label, outcome, permanent, expected log fragments
            ("invalid sender", _FakeBrevoResponse(400, {"code": "invalid_parameter", "message": leaky_message}),
             True, ("HTTP 400 invalid_parameter", "verified in Brevo")),
            ("bad key", _FakeBrevoResponse(401, {"code": "unauthorized", "message": "Key not found"}),
             True, ("HTTP 401 unauthorized", "BREVO_API_KEY")),
            ("no credits", _FakeBrevoResponse(402, {"code": "not_enough_credits", "message": leaky_message}),
             True, ("HTTP 402 not_enough_credits", "sending credits")),
            ("account blocked", _FakeBrevoResponse(403, {"code": "permission_denied", "message": leaky_message}),
             True, ("HTTP 403 permission_denied", "not be activated")),
            ("unprocessable", _FakeBrevoResponse(422, {"code": "invalid_parameter"}), True, ("HTTP 422",)),
            ("rate limited", _FakeBrevoResponse(429, {"code": "too_many_requests", "message": leaky_message}),
             False, ("HTTP 429 too_many_requests", "rate limit")),
            ("server error", _FakeBrevoResponse(500, ValueError("not json")), False, ("HTTP 500", "NOT sent")),
            ("bad gateway html", _FakeBrevoResponse(502, ValueError("<html>")), False, ("HTTP 502",)),
            ("redirect not followed",
             _FakeBrevoResponse(302, None, {"Location": "https://attacker.example/steal"}), False, ("HTTP 302",)),
            ("dns or refused", requests.ConnectionError("Failed to resolve api.brevo.com"), False,
             ("could not be reached", "ConnectionError")),
            ("timeout", requests.Timeout("read timed out"), False, ("could not be reached", "Timeout")),
            ("tls", requests.exceptions.SSLError("certificate verify failed"), False,
             ("could not be reached", "SSLError")),
        ]
        provider = _brevo_provider()
        self._use_provider(provider)
        for i, (label, outcome, permanent, fragments) in enumerate(cases):
            with self.subTest(label):
                captured: Dict[str, Any] = {}

                def fake_post(url: str, **kwargs: Any) -> Any:
                    captured.update(kwargs["json"])
                    captured["allow_redirects"] = kwargs.get("allow_redirects")
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                # Provider level: the permanent/temporary classification
                with patch("auth.email_service.requests.post", side_effect=fake_post), _capture_terminal():
                    with self.assertRaises(EmailDeliveryError) as ctx:
                        provider.send_otp_email(
                            to_email="direct@example.com", full_name="X", otp_code="246810",
                            purpose="login", ttl_minutes=10,
                        )
                self.assertEqual(ctx.exception.permanent, permanent)
                self.assertIsNone(ctx.exception.__cause__)  # no transport details chained along
                self.assertEqual(
                    str(ctx.exception), EMAIL_UNAVAILABLE_MESSAGE if permanent else EMAIL_SEND_FAILED_MESSAGE
                )
                self.assertIs(captured["allow_redirects"], False)

                # API level: the user sees the existing 503 messages, and nothing leaks.
                # (A fresh rate-limit window per case: this test is about mapping, not limits.)
                self.clock.advance(seconds=901)
                email = f"user{i}@gmail.com"
                with patch("auth.email_service.requests.post", side_effect=fake_post), _capture_terminal() as terminal:
                    r = self.client.post("/api/auth/register/start", json=_register_payload(email))
                self.assertEqual(r.status_code, 503)
                self.assertEqual(
                    r.json()["detail"], EMAIL_UNAVAILABLE_MESSAGE if permanent else EMAIL_SEND_FAILED_MESSAGE
                )
                output = terminal()
                for fragment in fragments:
                    self.assertIn(fragment, output)
                code = _extract_otp(captured["textContent"])
                for secret in (code, FAKE_BREVO_KEY, email, BREVO_SENDER, "victim@example.com",
                               "attacker.example", leaky_message, "Key not found"):
                    self.assertNotIn(secret, output)
                    self.assertNotIn(secret, r.text)

    def test_untrusted_error_codes_are_never_logged(self) -> None:
        provider = _brevo_provider()
        hostile_codes = [
            "victim@example.com",
            "bad\ncode injected log line",
            "x" * 200,
            {"nested": "object"},
            "has spaces",
        ]
        for hostile in hostile_codes:
            with self.subTest(code=str(hostile)[:20]):
                resp = _FakeBrevoResponse(400, {"code": hostile, "message": "victim@example.com"})
                with patch("auth.email_service.requests.post", return_value=resp), _capture_terminal() as terminal:
                    with self.assertRaises(EmailDeliveryError):
                        provider.send_welcome_email(to_email="victim@example.com", full_name="V")
                output = terminal()
                self.assertIn("Brevo rejected the email (HTTP 400).", output)
                self.assertNotIn("victim@example.com", output)
                self.assertNotIn("injected", output)
                self.assertNotIn("x" * 61, output)
        # A non-dict JSON body is handled too
        with patch("auth.email_service.requests.post", return_value=_FakeBrevoResponse(401, ["list"])), \
                _capture_terminal() as terminal:
            with self.assertRaises(EmailDeliveryError) as ctx:
                provider.send_welcome_email(to_email="a@example.com", full_name="A")
        self.assertTrue(ctx.exception.permanent)
        self.assertIn("HTTP 401", terminal())

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def test_invalid_brevo_config_is_a_clear_error_never_a_mock_fallback(self) -> None:
        bad_configs = {
            "no key": dict(brevo_api_key=None),
            "placeholder key": dict(brevo_api_key="CHANGE_ME_BREVO_API_KEY"),
            "smtp key instead of api key": dict(brevo_api_key="xsmtpsib-smtp-relay-key-not-an-api-key"),
            "key with a line break": dict(brevo_api_key="xkeysib-abc\ndef"),
            "no sender": dict(brevo_sender_email=None),
            "placeholder sender": dict(brevo_sender_email="CHANGE_ME_SENDER"),
            "sender with display name": dict(brevo_sender_email="TaskPilot <taskpilot.sender@gmail.com>"),
            "sender without domain": dict(brevo_sender_email="taskpilot.sender@localhost"),
            "sender not an address": dict(brevo_sender_email="taskpilot"),
            "empty sender name": dict(brevo_sender_name="   "),
            "multi-line sender name": dict(brevo_sender_name="TaskPilot\r\nBcc: victim@example.com"),
            "overlong sender name": dict(brevo_sender_name="T" * 71),
        }
        for label, overrides in bad_configs.items():
            with self.subTest(label):
                cfg = _brevo_settings(**overrides)
                cfg.validate_for_startup()  # development: backend still starts, email is refused
                problem = cfg.email_delivery_problem()
                self.assertIsNotNone(problem)
                self.assertIn("BREVO_", problem)
                with _capture_terminal() as terminal:
                    provider = build_email_provider(cfg)
                self.assertIsInstance(provider, UnconfiguredEmailProvider)
                self.assertNotIsInstance(provider, MockEmailProvider)
                self.assertIn("Email delivery is not configured", terminal())
                if cfg.brevo_api_key:
                    self.assertNotIn(cfg.brevo_api_key, terminal())
                    self.assertNotIn(cfg.brevo_api_key, problem)

                self._use_provider(provider, settings=cfg)
                with patch("auth.email_service.requests.post") as never_called, _capture_terminal():
                    r = self.client.post(
                        "/api/auth/register/start",
                        json=_register_payload(f"{label.replace(' ', '').replace('-', '')}@gmail.com"),
                    )
                never_called.assert_not_called()
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["detail"], EMAIL_NOT_CONFIGURED_MESSAGE)
                self.assertFalse(self.client.get("/api/auth/capabilities").json()["email_delivery_ready"])

        # A valid configuration is ready, and capabilities report it
        good = _brevo_settings()
        self.assertIsNone(good.email_delivery_problem())
        self._use_provider(build_email_provider(good), settings=good)
        caps = self.client.get("/api/auth/capabilities").json()
        self.assertEqual(caps["email_mode"], "brevo")
        self.assertTrue(caps["email_delivery_ready"])

    def test_environment_loading_selection_and_secret_hygiene(self) -> None:
        brevo_env = {
            "TASKPILOT_EMAIL_MODE": "Brevo",
            "BREVO_API_KEY": f"  {FAKE_BREVO_KEY}  ",
            "BREVO_SENDER_EMAIL": f" {BREVO_SENDER} ",
            "BREVO_SENDER_NAME": "TaskPilot Sign-in",
        }
        with patch.dict(os.environ, brevo_env):
            loaded = load_auth_settings()
        self.assertEqual(loaded.email_mode, "brevo")
        self.assertEqual(loaded.brevo_api_key, FAKE_BREVO_KEY)
        self.assertEqual(loaded.brevo_sender_email, BREVO_SENDER)
        self.assertEqual(loaded.brevo_sender_name, "TaskPilot Sign-in")
        self.assertNotIn(FAKE_BREVO_KEY, repr(loaded))
        self.assertIsNone(loaded.email_delivery_problem())

        with patch.dict(os.environ, {"TASKPILOT_EMAIL_MODE": "brevo"}):
            for name in ("BREVO_API_KEY", "BREVO_SENDER_EMAIL", "BREVO_SENDER_NAME"):
                os.environ.pop(name, None)
            defaults = load_auth_settings()
        self.assertEqual(defaults.brevo_sender_name, "TaskPilot")
        self.assertIsNone(defaults.brevo_api_key)
        self.assertIn("BREVO_API_KEY", defaults.email_delivery_problem() or "")

        provider = build_email_provider(_brevo_settings(brevo_sender_name="TaskPilot Sign-in"))
        self.assertIsInstance(provider, BrevoEmailProvider)
        self.assertNotIn(FAKE_BREVO_KEY, repr(provider))
        with patch("auth.email_service.requests.post", return_value=_FakeBrevoResponse(201, {})) as post:
            provider.send_welcome_email(to_email="a@example.com", full_name="A")
        self.assertEqual(post.call_args.kwargs["json"]["sender"]["name"], "TaskPilot Sign-in")

        # Brevo is HTTPS: it is not affected by the outbound-SMTP block that refuses Gmail mode
        self.assertIsInstance(build_email_provider(_brevo_settings(outbound_smtp_blocked=True)), BrevoEmailProvider)
        with _capture_terminal():
            self.assertIsInstance(
                build_email_provider(_gmail_settings(outbound_smtp_blocked=True)), UnconfiguredEmailProvider
            )

        # Brevo mode needs no Resend or Gmail settings; the other modes ignore Brevo settings
        self.assertIsInstance(
            build_email_provider(_brevo_settings(resend_api_key=None, resend_from_email=None)), BrevoEmailProvider
        )
        resend_cfg = _make_settings(
            env="development", email_mode="resend", resend_api_key=FAKE_RESEND_KEY,
            resend_from_email="TaskPilot <onboarding@resend.dev>",
            brevo_api_key=FAKE_BREVO_KEY, brevo_sender_email=BREVO_SENDER,
        )
        self.assertIsInstance(build_email_provider(resend_cfg), ResendEmailProvider)
        self.assertIsInstance(
            build_email_provider(_gmail_settings(brevo_api_key=FAKE_BREVO_KEY, brevo_sender_email=BREVO_SENDER)),
            GmailSMTPEmailProvider,
        )

        # Resend remains the default mode when TASKPILOT_EMAIL_MODE is unset
        with patch.dict(os.environ, {}):
            os.environ.pop("TASKPILOT_EMAIL_MODE", None)
            self.assertEqual(load_auth_settings().email_mode, "resend")

    def test_production_accepts_valid_brevo_and_refuses_invalid_brevo(self) -> None:
        def email_problems(cfg: AuthSettings) -> List[str]:
            return [p for p in cfg.production_problems() if "TASKPILOT_EMAIL_MODE" in p]

        good = _brevo_settings(env="production", cookie_secure=True)
        self.assertEqual(email_problems(good), [])
        for overrides in (
            dict(brevo_api_key=None),
            dict(brevo_api_key="xsmtpsib-smtp-key"),
            dict(brevo_sender_email=None),
        ):
            with self.subTest(overrides=list(overrides)):
                bad = _brevo_settings(env="production", cookie_secure=True, **overrides)
                problems = email_problems(bad)
                self.assertEqual(len(problems), 1)
                self.assertIn("TASKPILOT_EMAIL_MODE=brevo (BREVO_API_KEY, BREVO_SENDER_EMAIL)", problems[0])
                self.assertNotIn(FAKE_BREVO_KEY, " ".join(bad.production_problems()))
                with self.assertRaises(RuntimeError):
                    bad.validate_for_startup()

        # An unknown mode is still refused at startup
        with self.assertRaises(ValueError) as ctx:
            _make_settings(env="development", email_mode="sendgrid").validate_for_startup()
        self.assertIn("brevo", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
