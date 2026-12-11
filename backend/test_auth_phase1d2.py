"""
Phase 1D-2A backend tests: desktop OAuth client state, PKCE format, loopback error
redirects, refresh-token reuse (replay) detection, immediate bearer revocation and the
persistent development signing key.

Safety: in-memory SQLite only; Google is faked; the email provider is the mock and both
requests.post and smtplib.SMTP are blocked; signing-key files go to a temporary folder.
Nothing touches real accounts, the real auth database or %LOCALAPPDATA%.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import jwt as pyjwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main  # noqa: E402
from auth import config as auth_config  # noqa: E402
from auth import key_file_security as kfs  # noqa: E402
from auth.crypto import (  # noqa: E402
    DEV_KEY_ID_PREFIX,
    EdDSAKeyManager,
    load_or_create_dev_signing_key,
    mint_desktop_refresh_token,
    parse_desktop_refresh_token,
    pkce_s256_challenge,
)
from auth.db import SQLiteAuthRepository  # noqa: E402
from auth.dependencies import set_auth_service_for_testing  # noqa: E402
from auth.email_service import MockEmailProvider  # noqa: E402
from auth.google_oidc import VerifiedGoogleClaims  # noqa: E402
from auth.service import AuthService  # noqa: E402
from test_auth_phase1b import _FakeGoogleVerifier, _make_settings, _MutableClock  # noqa: E402

CLIENT_STATE = "clientState_" + "A1b2C3d4E5f6G7h8I9j0K1l2"  # 36 base64url chars
LOOPBACK = "http://127.0.0.1:49152/callback"


def _q(location: str) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))


class DesktopAuthPhase1D2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _MutableClock(datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc))
        self.repo = SQLiteAuthRepository(":memory:")
        self.repo.apply_migrations()
        self.email = MockEmailProvider()
        self.settings = _make_settings()
        self.google_claims = VerifiedGoogleClaims(
            sub="google-sub-1d2",
            email="Desk@Example.com",
            email_normalized="desk@example.com",
            email_verified=True,
            full_name="Desk Example",
            avatar_url=None,
        )
        self.google = _FakeGoogleVerifier(self.google_claims)
        self.svc = AuthService(
            settings=self.settings,
            repo=self.repo,
            email_provider=self.email,
            key_manager=EdDSAKeyManager(self.settings),
            google_verifier=self.google,
            now_fn=self.clock,
        )
        set_auth_service_for_testing(self.svc)
        self.client = TestClient(main.app)

        self.real_network_calls: list = []

        def _blocked_post(url: str, **kwargs: Any) -> Any:
            self.real_network_calls.append(url)
            raise requests.ConnectionError("Blocked: tests must not call real services")

        def _blocked_smtp(host: str, *args: Any, **kwargs: Any) -> Any:
            self.real_network_calls.append(f"smtp://{host}")
            raise ConnectionRefusedError("Blocked: tests must not open SMTP connections")

        for target, fake in (
            ("auth.email_service.requests.post", _blocked_post),
            ("auth.email_service.smtplib.SMTP", _blocked_smtp),
        ):
            guard = patch(target, side_effect=fake)
            guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self) -> None:
        set_auth_service_for_testing(None)
        self.repo.close()
        self.assertEqual(self.real_network_calls, [])

    # ── helpers ────────────────────────────────────────────────────────
    def _start(self, *, challenge: str, state: str | None = CLIENT_STATE, redirect: str = LOOPBACK):
        params = {"platform": "desktop", "redirect_uri": redirect, "code_challenge": challenge}
        if state is not None:
            params["state"] = state
        return self.client.get(f"/api/auth/google/start?{urllib.parse.urlencode(params)}", follow_redirects=False)

    def _server_state(self, start_resp) -> str:
        return _q(start_resp.headers["location"])["state"]

    def _desktop_session(self, email: str = "otp@example.com") -> dict:
        self.client.post(
            "/api/auth/register/start",
            json={"full_name": "Otp User", "email": email, "accepted_terms": True, "accepted_privacy": True},
        )
        otp = self.email.sent_messages[-1].otp_code
        resp = self.client.post(
            "/api/auth/desktop/otp/verify", json={"email": email, "otp": otp, "purpose": "register"}
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def _audit_events(self) -> list:
        rows = self.repo._conn.execute("SELECT event_type FROM auth_audit_events").fetchall()
        return [r[0] for r in rows]

    # ── client state + PKCE format ─────────────────────────────────────
    def test_desktop_start_requires_valid_client_state_and_s256_challenge(self) -> None:
        good = pkce_s256_challenge("v" * 64)
        self.assertEqual(self._start(challenge=good).status_code, 302)
        self.assertEqual(self._start(challenge=good, state=None).status_code, 400)
        self.assertEqual(self._start(challenge=good, state="short").status_code, 400)
        self.assertEqual(self._start(challenge=good, state="bad chars!" * 4).status_code, 400)
        self.assertEqual(self._start(challenge=good, state="x" * 129).status_code, 422)
        self.assertEqual(self._start(challenge=good[:-1]).status_code, 400)  # 42 chars
        self.assertEqual(self._start(challenge=good[:-1] + "=").status_code, 400)
        self.assertEqual(self._start(challenge=good + "A").status_code, 400)
        self.assertEqual(self._start(challenge=good, redirect="http://localhost:49152/callback").status_code, 400)
        self.assertEqual(self._start(challenge=good, redirect="http://127.0.0.1:49152/other").status_code, 400)
        # The web flow is unchanged and ignores `state` entirely
        web = self.client.get("/api/auth/google/start?platform=web&state=whatever", follow_redirects=False)
        self.assertEqual(web.status_code, 302)
        self.assertNotEqual(self._server_state(web), "whatever")

    def test_callback_echoes_client_state_not_server_state_for_new_and_existing_users(self) -> None:
        verifier = "pkce-verifier-" + "n" * 50
        start = self._start(challenge=pkce_s256_challenge(verifier))
        server_state = self._server_state(start)
        self.assertNotEqual(server_state, CLIENT_STATE)

        # New Google user -> onboarding token, the app's own state comes back
        cb = self.client.get(f"/api/auth/google/callback?code=ok-code&state={server_state}", follow_redirects=False)
        self.assertEqual(cb.status_code, 302)
        loc = cb.headers["location"]
        self.assertTrue(loc.startswith(LOOPBACK + "?"))
        q = _q(loc)
        self.assertEqual(q["state"], CLIENT_STATE)
        self.assertNotIn(server_state, loc)
        self.assertEqual(cb.headers.get("cache-control"), "no-store")

        comp = self.client.post(
            "/api/auth/google/complete-registration",
            json={
                "onboarding_token": q["onboarding_token"],
                "accepted_terms": True,
                "accepted_privacy": True,
                "code_verifier": verifier,
            },
        )
        self.assertEqual(comp.status_code, 200)
        ex = self.client.post("/api/auth/desktop/exchange", json={"code": comp.json()["code"], "code_verifier": verifier})
        self.assertEqual(ex.status_code, 200)

        # Existing user -> desktop code with the app's state
        verifier2 = "pkce-verifier-" + "e" * 50
        start2 = self._start(challenge=pkce_s256_challenge(verifier2), state=CLIENT_STATE[::-1])
        cb2 = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={self._server_state(start2)}", follow_redirects=False
        )
        q2 = _q(cb2.headers["location"])
        self.assertEqual(q2["state"], CLIENT_STATE[::-1])
        self.assertIn("code", q2)

        # The callback state is single use
        replay = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={self._server_state(start2)}", follow_redirects=False
        )
        self.assertEqual(replay.status_code, 401)

    def test_pkce_mismatch_and_single_use_desktop_code(self) -> None:
        self._desktop_session("existing@example.com")
        self.google.claims = VerifiedGoogleClaims(
            sub="google-sub-existing", email="existing@example.com", email_normalized="existing@example.com",
            email_verified=True, full_name="Existing", avatar_url=None,
        )
        verifier = "pkce-verifier-" + "p" * 50
        start = self._start(challenge=pkce_s256_challenge(verifier))
        cb = self.client.get(
            f"/api/auth/google/callback?code=ok-code&state={self._server_state(start)}", follow_redirects=False
        )
        code = _q(cb.headers["location"])["code"]
        bad = self.client.post("/api/auth/desktop/exchange", json={"code": code, "code_verifier": "w" * 64})
        self.assertEqual(bad.status_code, 401)
        # The failed attempt consumed the code: even the right verifier cannot use it now
        again = self.client.post("/api/auth/desktop/exchange", json={"code": code, "code_verifier": verifier})
        self.assertEqual(again.status_code, 401)

    def test_desktop_cancel_and_failure_return_to_loopback_with_client_state(self) -> None:
        start = self._start(challenge=pkce_s256_challenge("c" * 64))
        server_state = self._server_state(start)
        cancelled = self.client.get(
            f"/api/auth/google/callback?error=access_denied&state={server_state}", follow_redirects=False
        )
        self.assertEqual(cancelled.status_code, 302)
        q = _q(cancelled.headers["location"])
        self.assertEqual(q, {"error": "access_denied", "state": CLIENT_STATE})
        # The transaction is consumed: a later code for it is refused
        late = self.client.get(f"/api/auth/google/callback?code=ok-code&state={server_state}", follow_redirects=False)
        self.assertEqual(late.status_code, 401)

        # Google token exchange failure after the state matched -> loopback error, no details
        start2 = self._start(challenge=pkce_s256_challenge("d" * 64))
        failed = self.client.get(
            f"/api/auth/google/callback?code=bad-code&state={self._server_state(start2)}", follow_redirects=False
        )
        self.assertEqual(failed.status_code, 302)
        self.assertEqual(_q(failed.headers["location"]), {"error": "server_error", "state": CLIENT_STATE})

        # Unknown state -> plain JSON error, nothing redirected anywhere
        unknown = self.client.get("/api/auth/google/callback?error=access_denied&state=nope", follow_redirects=False)
        self.assertEqual(unknown.status_code, 400)

    def test_desktop_abort_never_consumes_a_web_transaction(self) -> None:
        web = self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        web_state = self.client.cookies.get("tp_oauth_tx")
        self.client.cookies.clear()  # a forged callback without the browser's cookie
        forged = self.client.get(f"/api/auth/google/callback?error=x&state={web_state}", follow_redirects=False)
        self.assertEqual(forged.status_code, 400)
        self.assertIsNotNone(self.repo.consume_oauth_transaction(state=self._server_state(web), now=self.clock.now))

    # ── refresh rotation + replay detection ────────────────────────────
    def test_refresh_token_format_and_mac(self) -> None:
        secret = self.settings.oauth_state_secret
        tok = mint_desktop_refresh_token(secret, "sid-1")
        self.assertEqual(parse_desktop_refresh_token(secret, tok), "sid-1")
        self.assertIsNone(parse_desktop_refresh_token("other-secret-0123456789abcdef", tok))
        parts = tok.split(".")
        forged = ".".join([parts[0], "sid-2", parts[2], parts[3]])
        self.assertIsNone(parse_desktop_refresh_token(secret, forged))
        self.assertIsNone(parse_desktop_refresh_token(secret, "legacy-opaque-token"))

    def test_rotated_refresh_token_replay_revokes_the_whole_session(self) -> None:
        data = self._desktop_session()
        r1 = data["refresh_token"]
        self.assertTrue(r1.startswith("rt1."))
        ok = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": r1})
        self.assertEqual(ok.status_code, 200)
        r2 = ok.json()["refresh_token"]
        access2 = ok.json()["access_jwt"]
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {access2}"}).status_code, 200)

        replay = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": r1})
        self.assertEqual(replay.status_code, 401)
        self.assertIn("refresh_token_reuse_detected", self._audit_events())
        # The legitimate (current) token is now dead too, and so is its access token
        self.assertEqual(self.client.post("/api/auth/desktop/refresh", json={"refresh_token": r2}).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {access2}"}).status_code, 401)

    def test_forged_refresh_token_cannot_revoke_a_session(self) -> None:
        data = self._desktop_session()
        sid = data["session_id"]
        forged = f"rt1.{sid}.{'A' * 43}.{'B' * 43}"
        self.assertEqual(self.client.post("/api/auth/desktop/refresh", json={"refresh_token": forged}).status_code, 401)
        self.assertNotIn("refresh_token_reuse_detected", self._audit_events())
        ok = self.client.post("/api/auth/desktop/refresh", json={"refresh_token": data["refresh_token"]})
        self.assertEqual(ok.status_code, 200)

    # ── revocation ─────────────────────────────────────────────────────
    def test_logout_revokes_access_token_immediately_and_lease_is_not_a_bearer(self) -> None:
        data = self._desktop_session()
        bearer = {"Authorization": f"Bearer {data['access_jwt']}"}
        self.assertEqual(self.client.get("/api/auth/me", headers=bearer).status_code, 200)
        lease_bearer = {"Authorization": f"Bearer {data['desktop_offline_lease']}"}
        self.assertEqual(self.client.get("/api/auth/me", headers=lease_bearer).status_code, 401)

        lo = self.client.post("/api/auth/desktop/logout", json={"refresh_token": data["refresh_token"]})
        self.assertEqual(lo.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=bearer).status_code, 401)
        self.assertEqual(
            self.client.post("/api/auth/desktop/refresh", json={"refresh_token": data["refresh_token"]}).status_code, 401
        )

    def test_remote_revocation_from_another_device(self) -> None:
        a = self._desktop_session("multi@example.com")
        self.client.post("/api/auth/otp/request", json={"email": "multi@example.com"})
        self.clock.advance(seconds=61)
        self.client.post("/api/auth/otp/request", json={"email": "multi@example.com"})
        otp = self.email.sent_messages[-1].otp_code
        b = self.client.post(
            "/api/auth/desktop/otp/verify", json={"email": "multi@example.com", "otp": otp, "purpose": "login"}
        ).json()
        revoke = self.client.post(
            f"/api/auth/sessions/{a['session_id']}/revoke", headers={"Authorization": f"Bearer {b['access_jwt']}"}
        )
        self.assertEqual(revoke.status_code, 200)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {a['access_jwt']}"}).status_code, 401
        )
        self.assertEqual(
            self.client.post("/api/auth/desktop/refresh", json={"refresh_token": a["refresh_token"]}).status_code, 401
        )

    # ── M1: desktop Google sign-up is bound to the app's PKCE verifier ─────
    def _desktop_onboarding(self, verifier: str) -> str:
        start = self._start(challenge=pkce_s256_challenge(verifier))
        cb = self.client.get(f"/api/auth/google/callback?code=ok-code&state={self._server_state(start)}", follow_redirects=False)
        self.assertEqual(cb.status_code, 302)
        return _q(cb.headers["location"])["onboarding_token"]

    def _complete(self, token: str, verifier: str | None = None):
        body = {"onboarding_token": token, "accepted_terms": True, "accepted_privacy": True}
        if verifier is not None:
            body["code_verifier"] = verifier
        return self.client.post("/api/auth/google/complete-registration", json=body)

    def test_desktop_registration_with_valid_proof_succeeds_once(self) -> None:
        verifier = "pkce-verifier-" + "v" * 50
        token = self._desktop_onboarding(verifier)
        ok = self._complete(token, verifier)
        self.assertEqual(ok.status_code, 200)
        self.assertIsNotNone(self.repo.get_user_by_email("desk@example.com"))
        ex = self.client.post("/api/auth/desktop/exchange", json={"code": ok.json()["code"], "code_verifier": verifier})
        self.assertEqual(ex.status_code, 200)
        # Replay of the same onboarding token, even with the correct proof, is refused
        self.assertEqual(self._complete(token, verifier).status_code, 401)

    def test_desktop_registration_without_proof_is_refused_and_burns_the_token(self) -> None:
        verifier = "pkce-verifier-" + "m" * 50
        token = self._desktop_onboarding(verifier)
        missing = self._complete(token)
        self.assertEqual(missing.status_code, 401)
        self.assertIsNone(self.repo.get_user_by_email("desk@example.com"))
        self.assertIn("google_onboarding_pkce_failed", self._audit_events())
        # The token is single use: the real app must restart sign-in (fail closed)
        self.assertEqual(self._complete(token, verifier).status_code, 401)
        self.assertIsNone(self.repo.get_user_by_email("desk@example.com"))

    def test_desktop_registration_with_wrong_proof_is_refused(self) -> None:
        verifier = "pkce-verifier-" + "w" * 50
        token = self._desktop_onboarding(verifier)
        # A well-formed verifier from some other sign-in attempt
        wrong = self._complete(token, "pkce-verifier-" + "x" * 50)
        self.assertEqual(wrong.status_code, 401)
        self.assertIsNone(self.repo.get_user_by_email("desk@example.com"))
        self.assertEqual(self._complete(token, verifier).status_code, 401)  # replay after failure
        # A malformed verifier is rejected by validation before the token is touched
        token2 = self._desktop_onboarding(verifier)
        self.assertEqual(self._complete(token2, "short").status_code, 422)
        self.assertEqual(self._complete(token2, verifier).status_code, 200)

    def test_web_google_registration_is_unchanged(self) -> None:
        start = self.client.get("/api/auth/google/start?platform=web", follow_redirects=False)
        self.assertEqual(start.status_code, 302)
        cb = self.client.get(f"/api/auth/google/callback?code=ok-code&state={self._server_state(start)}", follow_redirects=False)
        self.assertEqual(cb.status_code, 302)
        self.assertIn("/auth/consent?onboarding_token=", cb.headers["location"])
        token = cb.headers["location"].split("onboarding_token=", 1)[1]
        done = self._complete(token)  # web sends no verifier
        self.assertEqual(done.status_code, 200)
        self.assertTrue(done.json()["authenticated"])
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)

    def test_expired_session_rejects_bearer(self) -> None:
        data = self._desktop_session()
        self.clock.advance(days=31)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {data['access_jwt']}"}).status_code, 401
        )


class DevSigningKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="tp_1d2_devkey_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.key_path = os.path.join(self.tmp, "nested", "dev_jwt_ed25519.pem")

    def test_development_key_persists_across_restarts_and_is_never_overwritten(self) -> None:
        dev = _make_settings(env="development", jwt_private_key_pem=None, jwt_dev_key_path=self.key_path)
        first = EdDSAKeyManager(dev)
        self.assertFalse(first.ephemeral)
        self.assertTrue(Path(self.key_path).is_file())
        before = Path(self.key_path).read_bytes()
        second = EdDSAKeyManager(dev)
        self.assertEqual(first.public_jwk(), second.public_jwk())
        self.assertEqual(Path(self.key_path).read_bytes(), before)
        lease = first.issue_desktop_offline_lease(user_id="u", email="e@example.com", session_id="s", ttl_seconds=60)
        claims = EdDSAKeyManager.verify_jwt_with_jwks(lease, second.jwks_document(), audience="taskpilot-desktop-offline")
        self.assertEqual(claims["sid"], "s")
        self.assertEqual(load_or_create_dev_signing_key(self.key_path).public_key().public_bytes_raw(),
                         first.public_key.public_bytes_raw())

    def test_test_env_stays_ephemeral_and_writes_nothing(self) -> None:
        test = _make_settings(env="test", jwt_private_key_pem=None, jwt_dev_key_path=self.key_path)
        self.assertTrue(EdDSAKeyManager(test).ephemeral)
        self.assertFalse(Path(self.key_path).exists())

    def test_production_still_requires_a_configured_key(self) -> None:
        prod = _make_settings(env="production", jwt_private_key_pem=None, jwt_dev_key_path=self.key_path)
        with self.assertRaises(RuntimeError):
            EdDSAKeyManager(prod)
        self.assertFalse(Path(self.key_path).exists())

    def test_dev_key_path_resolution(self) -> None:
        self.assertIsNone(auth_config.resolve_dev_jwt_key_path("test", False))
        self.assertIsNone(auth_config.resolve_dev_jwt_key_path("production", False))
        self.assertIsNone(auth_config.resolve_dev_jwt_key_path("development", True))
        with patch.dict(os.environ, {"TASKPILOT_JWT_DEV_KEY_PATH": self.key_path}):
            self.assertEqual(auth_config.resolve_dev_jwt_key_path("development", False), str(Path(self.key_path).resolve()))
        inside = str(auth_config.REPO_ROOT / "backend" / "dev_key.pem")
        with patch.dict(os.environ, {"TASKPILOT_JWT_DEV_KEY_PATH": inside}):
            # Loading settings never fails (the organizer must keep working)...
            resolved_inside = auth_config.resolve_dev_jwt_key_path("development", False)
        # ...but the key is refused when it would be created inside the repository.
        with self.assertRaises(RuntimeError):
            auth_config.validate_dev_jwt_key_path(resolved_inside)
        dev_inside = _make_settings(env="development", jwt_private_key_pem=None, jwt_dev_key_path=resolved_inside)
        with self.assertRaises(RuntimeError):
            EdDSAKeyManager(dev_inside)
        self.assertFalse(Path(inside).exists())
        with patch.dict(os.environ, {"TASKPILOT_JWT_DEV_KEY_PATH": ""}, clear=False):
            default = auth_config.resolve_dev_jwt_key_path("development", False)
            self.assertTrue(default.endswith(os.path.join("TaskPilot", "auth", "dev_jwt_ed25519.pem")))
        self.assertFalse(Path(self.key_path).exists())  # resolution never creates files

    # ── M5: owner-only permissions ──────────────────────────────────────
    def _pem(self) -> bytes:
        return ed25519.Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )

    def _plain_existing_key(self) -> Path:
        """A key written the old way: permissions inherited from the folder."""
        target = Path(self.key_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self._pem())
        if not kfs.IS_WINDOWS:
            os.chmod(target, 0o644)
        return target

    def test_new_key_file_is_owner_only_without_inherited_permissions(self) -> None:
        load_or_create_dev_signing_key(self.key_path)
        target = Path(self.key_path)
        self.assertTrue(kfs.is_owner_only(target))
        if kfs.IS_WINDOWS:
            dacl = kfs.file_dacl_sddl(target)
            self.assertTrue(dacl.startswith("D:P"))
            self.assertNotIn(";ID;", dacl)
            self.assertEqual(dacl, f"D:P(A;;FA;;;{kfs.current_user_sid()})")
        else:
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)

    def test_existing_key_is_restricted_without_changing_its_contents(self) -> None:
        target = self._plain_existing_key()
        self.assertFalse(kfs.is_owner_only(target))
        before = target.read_bytes()
        expected = serialization.load_pem_private_key(before, password=None).public_key().public_bytes_raw()
        loaded = load_or_create_dev_signing_key(self.key_path)
        self.assertEqual(target.read_bytes(), before)  # same bytes: never rewritten or regenerated
        self.assertEqual(loaded.public_key().public_bytes_raw(), expected)
        self.assertTrue(kfs.is_owner_only(target))
        load_or_create_dev_signing_key(self.key_path)  # already safe: loads again unchanged
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(kfs.IS_WINDOWS, "Windows ownership check")
    def test_key_owned_by_another_account_is_refused_untouched(self) -> None:
        target = self._plain_existing_key()
        before, dacl_before = target.read_bytes(), kfs.file_dacl_sddl(target)
        with patch.object(kfs, "file_owner_sid", return_value="S-1-5-21-1-2-3-9999"):
            with self.assertRaises(kfs.KeyFilePermissionError) as ctx:
                load_or_create_dev_signing_key(self.key_path)
        self.assertIn("Recovery", str(ctx.exception))
        self.assertNotIn("PRIVATE KEY", str(ctx.exception))
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(kfs.file_dacl_sddl(target), dacl_before)

    def test_unfixable_permissions_fail_safely(self) -> None:
        target = self._plain_existing_key()
        before = target.read_bytes()
        setter = "_apply_owner_only_dacl" if kfs.IS_WINDOWS else "chmod"
        owner = kfs if kfs.IS_WINDOWS else kfs.os
        # 1. Applying permissions raises -> refused with recovery steps
        with patch.object(owner, setter, side_effect=PermissionError(5, "denied")):
            with self.assertRaises(kfs.KeyFilePermissionError) as ctx:
                load_or_create_dev_signing_key(self.key_path)
        self.assertIn("Recovery", str(ctx.exception))
        # 2. Applying "succeeds" but the result is still broad -> refused (verified, never assumed)
        with patch.object(owner, setter, return_value=None):
            with self.assertRaises(kfs.KeyFilePermissionError):
                EdDSAKeyManager(_make_settings(env="development", jwt_private_key_pem=None, jwt_dev_key_path=self.key_path))
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(kfs.is_owner_only(target))

    def test_dacl_parser_rejects_anything_but_protected_owner_only(self) -> None:
        me = "S-1-5-21-1-2-3-1001"
        self.assertTrue(kfs.dacl_is_owner_only(f"D:P(A;;FA;;;{me})", me))
        self.assertTrue(kfs.dacl_is_owner_only(f"D:PAI(A;;FA;;;{me})", me))
        for bad in (
            f"D:(A;;FA;;;{me})",  # not protected: inheritance still applies
            f"D:P(A;ID;FA;;;{me})",  # inherited entry
            f"D:P(A;;FA;;;{me})(A;;0x1200a9;;;S-1-5-21-1-2-3-1007)",  # another account
            f"D:P(A;;FA;;;{me})(A;;FA;;;SY)",
            f"D:P(D;;FA;;;{me})",  # not an allow entry
            "D:P",
            "",
        ):
            self.assertFalse(kfs.dacl_is_owner_only(bad, me), bad)

    # ── Low 1: atomic creation ──────────────────────────────────────────
    def _leftovers(self) -> list:
        folder = Path(self.key_path).parent
        return [p.name for p in folder.iterdir() if p.name.endswith(".tmp")] if folder.exists() else []

    def test_crash_while_writing_leaves_no_partial_active_key(self) -> None:
        with patch("auth.crypto.os.fsync", side_effect=OSError(28, "disk full")):
            with self.assertRaises(OSError):
                load_or_create_dev_signing_key(self.key_path)
        self.assertFalse(Path(self.key_path).exists())
        self.assertEqual(self._leftovers(), [])
        load_or_create_dev_signing_key(self.key_path)  # the next start creates a complete key
        self.assertTrue(Path(self.key_path).is_file())

    def test_concurrent_startup_produces_exactly_one_key(self) -> None:
        import threading

        barrier = threading.Barrier(8)
        results: list = []
        errors: list = []

        def worker() -> None:
            try:
                barrier.wait()
                results.append(load_or_create_dev_signing_key(self.key_path).public_key().public_bytes_raw())
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        self.assertEqual(len(set(results)), 1)
        on_disk = serialization.load_pem_private_key(Path(self.key_path).read_bytes(), password=None)
        self.assertEqual(on_disk.public_key().public_bytes_raw(), results[0])
        self.assertEqual(self._leftovers(), [])
        self.assertTrue(kfs.is_owner_only(Path(self.key_path)))

    def test_losing_the_publish_race_loads_the_winners_key(self) -> None:
        import auth.crypto as crypto_mod

        real_publish = crypto_mod.publish_no_replace
        winner = ed25519.Ed25519PrivateKey.generate()

        def other_process_wins(tmp, target):
            tmp2, fh = kfs.create_private_temp(Path(target).parent, "winner")
            with fh:
                fh.write(winner.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            self.assertTrue(real_publish(tmp2, target))
            return real_publish(tmp, target)  # ours now finds the target and must not replace it

        with patch.object(crypto_mod, "publish_no_replace", side_effect=other_process_wins):
            loaded = load_or_create_dev_signing_key(self.key_path)
        self.assertEqual(loaded.public_key().public_bytes_raw(), winner.public_key().public_bytes_raw())
        self.assertEqual(self._leftovers(), [])

    def test_damaged_existing_key_is_reported_not_replaced(self) -> None:
        target = Path(self.key_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")  # e.g. left by a crash under the old, non-atomic code
        with self.assertRaises(RuntimeError) as ctx:
            load_or_create_dev_signing_key(self.key_path)
        self.assertIn("will not replace", str(ctx.exception))
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), b"")

    # ── Low 2: separate development key id ─────────────────────────────
    def test_dev_key_has_its_own_stable_kid_and_old_tokens_still_verify(self) -> None:
        dev = _make_settings(env="development", jwt_private_key_pem=None, jwt_dev_key_path=self.key_path)
        first, second = EdDSAKeyManager(dev), EdDSAKeyManager(dev)
        self.assertTrue(first.key_id.startswith(DEV_KEY_ID_PREFIX))
        self.assertNotEqual(first.key_id, dev.jwt_key_id)
        self.assertEqual(first.key_id, second.key_id)  # stable across restarts
        self.assertEqual(first.jwks_document()["keys"][0]["kid"], first.key_id)
        access = first.issue_desktop_access_jwt(user_id="u", email="e@example.com", session_id="s", ttl_seconds=60)
        self.assertEqual(pyjwt.get_unverified_header(access)["kid"], first.key_id)
        self.assertEqual(second.verify_jwt(access, audience="taskpilot-api")["sid"], "s")

        # A token issued before this change (same dev key, old shared kid) still verifies
        now = int(datetime.now(timezone.utc).timestamp())
        legacy = pyjwt.encode(
            {"iss": "https://api.taskpilot.com", "aud": "taskpilot-api", "sub": "u", "sid": "s",
             "token_use": "desktop_access", "iat": now, "exp": now + 60},
            first.private_key, algorithm="EdDSA", headers={"kid": dev.jwt_key_id, "typ": "JWT"},
        )
        self.assertEqual(second.verify_jwt(legacy, audience="taskpilot-api")["sub"], "u")
        # A different key never verifies, whatever kid it claims
        forged = pyjwt.encode(
            {"iss": "https://api.taskpilot.com", "aud": "taskpilot-api", "sub": "u", "sid": "s", "iat": now, "exp": now + 60},
            ed25519.Ed25519PrivateKey.generate(), algorithm="EdDSA", headers={"kid": first.key_id},
        )
        with self.assertRaises(pyjwt.InvalidSignatureError):
            second.verify_jwt(forged, audience="taskpilot-api")

        # Configured and test (ephemeral) keys keep the configured id
        self.assertEqual(EdDSAKeyManager(_make_settings(env="test", jwt_private_key_pem=None)).key_id, dev.jwt_key_id)
        configured = _make_settings(env="development", jwt_private_key_pem=self._pem().decode(), jwt_dev_key_path=None)
        self.assertEqual(EdDSAKeyManager(configured).key_id, configured.jwt_key_id)


if __name__ == "__main__":
    unittest.main()
