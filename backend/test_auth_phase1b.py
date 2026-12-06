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

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main  # noqa: E402
from auth.config import AuthSettings, load_auth_settings  # noqa: E402
from auth.crypto import EdDSAKeyManager, pkce_s256_challenge  # noqa: E402
from auth.db import SQLiteAuthRepository  # noqa: E402
from auth.dependencies import resolve_client_ip, set_auth_service_for_testing  # noqa: E402
from auth.email_service import EmailDeliveryError, MockEmailProvider, ResendEmailProvider  # noqa: E402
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

    def tearDown(self) -> None:
        set_auth_service_for_testing(None)
        self.repo.close()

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
            database_url="postgresql://user:pass@db.example.com:5432/taskpilot",
            jwt_private_key_pem=pem,
            cookie_secure=True,
            test_ephemeral_secrets=False,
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
        self.assertEqual(len(self.email.sent_messages), 0)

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

        # 2. Callback without matching state cookie fails
        bad_state = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state=wrong-state",
            follow_redirects=False,
        )
        self.assertEqual(bad_state.status_code, 401)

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

            def verify_oauth2_token(self, token: str, req: Any, audience: str) -> Dict[str, Any]:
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
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49999/callback&code_challenge={challenge}",
            follow_redirects=False,
        )
        self.assertEqual(g_start.status_code, 302)
        bad_redir = self.client.get(
            f"/api/auth/google/start?platform=desktop&redirect_uri=https://evil.com/callback&code_challenge={challenge}",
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
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49999/callback&code_challenge={challenge}",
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
            f"/api/auth/google/start?platform=desktop&redirect_uri=http://127.0.0.1:49998/callback&code_challenge={challenge2}",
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

