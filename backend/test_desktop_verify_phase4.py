"""
Phase 4 (step 5) — verify-only authentication for the production desktop backend.

Tokens are minted by the real EdDSAKeyManager with a synthetic "production" key (the same
code Render runs), and checked by the desktop backend with the PUBLIC JWKS only.
Everything is synthetic: generated key pairs, in-memory/fake JWKS servers, temporary
databases and folders. No network access beyond a throw-away HTTP server on 127.0.0.1.
"""

from __future__ import annotations

import http.server
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

import main
from auth import desktop_verify as dv
from auth.config import load_auth_settings
from auth.crypto import EdDSAKeyManager
from auth.dependencies import build_auth_service, get_auth_service, set_auth_service_for_testing
from local_data import identity
from local_data.authz import ENFORCE_ENV
from organizer.auth import get_auth_token
from test_local_data_phase2a import _TempDbMixin
from test_production_hardening_phase4 import production_settings

ISSUER = "https://api.taskpilot.com"
JWKS_URL = "https://api.taskpilot.com/api/auth/jwks"


def _pem(key: ed25519.Ed25519PrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


class RenderKey:
    """A synthetic stand-in for the cloud API's signing key, using the production code path."""

    def __init__(self, kid: str = "tp-ed25519-2027-01") -> None:
        self.private = ed25519.Ed25519PrivateKey.generate()
        self.kid = kid
        self.manager = EdDSAKeyManager(production_settings(jwt_private_key_pem=_pem(self.private), jwt_key_id=kid))

    def jwk(self) -> Dict[str, Any]:
        return self.manager.public_jwk()

    def access(self, sub: str = "user-alice", ttl: int = 900) -> str:
        return self.manager.issue_desktop_access_jwt(user_id=sub, email="a@example.com", session_id="sess-1", ttl_seconds=ttl)

    def lease(self, sub: str = "user-alice", ttl: int = 72 * 3600) -> str:
        return self.manager.issue_desktop_offline_lease(user_id=sub, email="a@example.com", session_id="sess-1", ttl_seconds=ttl)

    def custom(self, *, headers: Optional[dict] = None, drop: tuple = (), **claims: Any) -> str:
        now = int(time.time())
        payload = {"iss": ISSUER, "aud": "taskpilot-api", "sub": "user-alice", "email": "a@example.com", "sid": "sess-1",
                   "token_use": "desktop_access", "iat": now, "exp": now + 900, "jti": "j" * 32}
        payload.update(claims)
        for name in drop:
            payload.pop(name, None)
        return jwt.encode(payload, self.private, algorithm="EdDSA", headers={"kid": self.kid, **(headers or {})})


class FakeJwks:
    """A JWKS endpoint stand-in: counts fetches, can fail or serve any document."""

    def __init__(self, *keys: RenderKey) -> None:
        self.doc: Any = {"keys": [k.jwk() for k in keys]}
        self.fail = False
        self.calls = 0

    def serve(self, *keys: RenderKey) -> None:
        self.doc = {"keys": [k.jwk() for k in keys]}

    def __call__(self, url: str) -> Any:
        self.calls += 1
        if url != JWKS_URL:
            raise AssertionError("unexpected JWKS URL")
        if self.fail:
            raise OSError("offline")
        return self.doc


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


def verifier(fetcher: FakeJwks, clock: Optional[Clock] = None, cache: Optional[Path] = None) -> dv.RemoteJwksVerifier:
    return dv.RemoteJwksVerifier(issuer=ISSUER, jwks_url=JWKS_URL, fetcher=fetcher, cache_path=cache,
                                 clock=clock or time.time)


class VerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.key = RenderKey()
        self.jwks = FakeJwks(self.key)
        self.v = verifier(self.jwks)

    def test_valid_render_issued_access_token_and_lease(self) -> None:
        claims = self.v.verify_access(self.key.access())
        self.assertEqual((claims["sub"], claims["token_use"], claims["iss"]), ("user-alice", "desktop_access", ISSUER))
        lease = self.v.verify_lease(self.key.lease())
        self.assertEqual((lease["sub"], lease["scope"]), ("user-alice", "local_desktop_only"))
        self.assertEqual(self.jwks.calls, 1)  # cached

    def assertRejected(self, token: str, *, lease: bool = False) -> None:
        with self.assertRaises(dv.TokenRejected):
            (self.v.verify_lease if lease else self.v.verify_access)(token)

    def test_invalid_signature(self) -> None:
        impostor = RenderKey(kid=self.key.kid)  # same kid, different private key
        self.assertRejected(impostor.access())
        token = self.key.access()
        head, body, sig = token.split(".")
        self.assertRejected(f"{head}.{body}.{sig[:-4]}AAAA")

    def test_wrong_issuer_audience_and_type(self) -> None:
        self.assertRejected(self.key.custom(iss="https://evil.example.com"))
        self.assertRejected(self.key.custom(aud="taskpilot-desktop-offline"))
        self.assertRejected(self.key.lease())  # lease presented as an access token
        self.assertRejected(self.key.access(), lease=True)  # access token presented as a lease
        self.assertRejected(self.key.custom(token_use="desktop_offline_lease"))
        self.assertRejected(self.key.custom(aud="taskpilot-desktop-offline", token_use="desktop_offline_lease",
                                            scope="everything"), lease=True)

    def test_expiry_and_times(self) -> None:
        now = int(time.time())
        self.assertRejected(self.key.custom(iat=now - 1200, exp=now - 120))  # expired beyond the leeway
        self.assertRejected(self.key.custom(iat=now + 600, exp=now + 1200))  # issued in the future
        self.assertRejected(self.key.custom(exp=now + 2 * 24 * 3600))  # access lifetime > 1 h
        self.v.verify_access(self.key.custom(iat=now - 900, exp=now - 30))  # within 60 s leeway

    def test_required_claims(self) -> None:
        for claim in ("sub", "sid", "jti", "exp", "iat", "iss", "aud"):
            with self.subTest(claim=claim):
                self.assertRejected(self.key.custom(drop=(claim,)))

    def test_header_and_garbage(self) -> None:
        hs = jwt.encode({"sub": "x", "iss": ISSUER, "aud": "taskpilot-api"}, "secret-secret-secret-secret-1234",
                        algorithm="HS256", headers={"kid": self.key.kid})
        self.assertRejected(hs)
        unsigned = jwt.encode({"sub": "x"}, None, algorithm="none")
        self.assertRejected(unsigned)
        no_kid = jwt.encode({"sub": "x"}, self.key.private, algorithm="EdDSA")
        self.assertRejected(no_kid)
        for junk in ("", "abc", "a.b.c", "x" * 5000):
            self.assertRejected(junk)

    def test_unknown_key_refetches_once_then_is_rate_limited(self) -> None:
        clock = Clock()
        v = verifier(self.jwks, clock)
        v.verify_access(self.key.access())
        stranger = RenderKey(kid="tp-ed25519-unknown")
        with self.assertRaises(dv.TokenRejected):
            v.verify_access(stranger.access())
        self.assertEqual(self.jwks.calls, 1)  # within 60 s of the first fetch: no re-fetch storm
        clock.now += 61
        with self.assertRaises(dv.TokenRejected):
            v.verify_access(stranger.access())
        self.assertEqual(self.jwks.calls, 2)
        with self.assertRaises(dv.TokenRejected):
            v.verify_access(stranger.access())
        self.assertEqual(self.jwks.calls, 2)

    def test_key_rotation(self) -> None:
        clock = Clock()
        v = verifier(self.jwks, clock)
        v.verify_access(self.key.access())
        new = RenderKey(kid="tp-ed25519-2027-02")
        self.jwks.serve(self.key, new)  # rotation: both published
        clock.now += 61
        v.verify_access(new.access())  # unknown kid -> re-fetch -> accepted
        self.assertEqual(self.jwks.calls, 2)
        v.verify_access(self.key.access())  # the old key still verifies while published
        self.jwks.serve(new)  # old key retired
        clock.now += dv.REFRESH_AFTER_SECONDS + 1
        v.verify_access(new.access())
        with self.assertRaises(dv.TokenRejected):
            v.verify_access(self.key.access())

    def test_jwks_unavailable_fails_closed(self) -> None:
        self.jwks.fail = True
        clock = Clock()
        v = verifier(self.jwks, clock)
        with self.assertRaises(dv.VerificationUnavailable):
            v.verify_access(self.key.access())
        self.assertFalse(v.has_keys())
        self.jwks.fail = False
        with self.assertRaises(dv.VerificationUnavailable):  # rate limited: no new attempt yet
            v.verify_access(self.key.access())
        clock.now += 61
        v.verify_access(self.key.access())

    def test_stale_cache(self) -> None:
        clock = Clock()
        v = verifier(self.jwks, clock)
        v.verify_access(self.key.access())
        self.jwks.fail = True
        clock.now += dv.REFRESH_AFTER_SECONDS + 10  # stale, refresh fails: cached keys still used
        lease_now = self.key.lease()  # token times are real; only the key cache ages
        v.verify_lease(lease_now)
        clock.now += dv.MAX_STALE_SECONDS  # beyond max_stale and still offline: fail closed
        with self.assertRaises(dv.VerificationUnavailable):
            v.verify_lease(lease_now)
        self.jwks.fail = False
        clock.now += dv.MIN_REFETCH_INTERVAL_SECONDS + 1  # the next attempt after the retry interval
        v.verify_lease(lease_now)  # recovers as soon as the keys can be fetched again

    def test_malformed_jwks_never_replaces_good_keys(self) -> None:
        clock = Clock()
        v = verifier(self.jwks, clock)
        v.verify_access(self.key.access())
        bad_docs = [
            {"keys": []},
            {"keys": [{"kty": "RSA", "kid": self.key.kid, "n": "x", "e": "AQAB"}]},
            {"keys": [{**self.key.jwk(), "x": "short"}]},
            {"keys": [{**self.key.jwk(), "alg": "HS256"}]},
            "not json object",
        ]
        for doc in bad_docs:
            self.jwks.doc = doc
            clock.now += dv.REFRESH_AFTER_SECONDS + 1
            v.verify_access(self.key.access())

    def test_disk_cache_survives_an_offline_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "auth" / "remote_jwks_cache.json"
            verifier(self.jwks, cache=cache).verify_access(self.key.access())
            saved = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(saved["issuer"], ISSUER)
            self.assertNotIn('"d"', cache.read_text(encoding="utf-8"))  # public keys only
            offline = FakeJwks(self.key)
            offline.fail = True
            restarted = verifier(offline, cache=cache)
            restarted.verify_lease(self.key.lease())
            self.assertEqual(offline.calls, 0)
            # A cache written for another issuer or JWKS address, or a damaged one, is ignored.
            other = dv.RemoteJwksVerifier(issuer="https://other.example.com", jwks_url="https://other.example.com/jwks",
                                          fetcher=offline, cache_path=cache)
            self.assertFalse(other.has_keys())
            cache.write_text("{not json", encoding="utf-8")
            self.assertFalse(verifier(offline, cache=cache).has_keys())

    def test_configuration_validation(self) -> None:
        for issuer in ("http://api.taskpilot.com", "https://api.taskpilot.com/path", "", "ftp://x"):
            with self.assertRaises(RuntimeError):
                dv.RemoteJwksVerifier(issuer=issuer, jwks_url=JWKS_URL, fetcher=self.jwks)
        for url in ("http://api.taskpilot.com/api/auth/jwks", "https://u:p@api.taskpilot.com/jwks", "file:///c:/jwks"):
            with self.assertRaises(RuntimeError):
                dv.RemoteJwksVerifier(issuer=ISSUER, jwks_url=url, fetcher=self.jwks)
        dv.RemoteJwksVerifier(issuer=ISSUER, jwks_url="http://127.0.0.1:8001/api/auth/jwks", fetcher=self.jwks)
        with patch.dict(os.environ, {dv.MODE_ENV: "sometimes"}):
            with self.assertRaises(RuntimeError):
                dv.desktop_auth_mode()


class _JwksHandler(http.server.BaseHTTPRequestHandler):
    routes: Dict[str, Any] = {}

    def do_GET(self) -> None:  # noqa: N802
        status, body, headers = self.routes.get(self.path, (404, b"", {}))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class FetchTests(unittest.TestCase):
    def test_fetch_over_http_rules(self) -> None:
        key = RenderKey()
        good = json.dumps({"keys": [key.jwk()]}).encode()
        _JwksHandler.routes = {
            "/jwks": (200, good, {"Content-Type": "application/json"}),
            "/redirect": (302, b"", {"Location": "/jwks"}),
            "/big": (200, b"{" + b" " * (dv.MAX_JWKS_BYTES + 10) + b"}", {}),
            "/error": (500, b"{}", {}),
        }
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _JwksHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        self.assertEqual(dv.fetch_jwks(f"{base}/jwks")["keys"][0]["kid"], key.kid)
        for path in ("/redirect", "/big", "/error"):
            with self.subTest(path=path), self.assertRaises(Exception):
                dv.fetch_jwks(f"{base}{path}")
        v = dv.RemoteJwksVerifier(issuer=ISSUER, jwks_url=f"{base}/jwks", cache_path=None)
        self.assertEqual(v.verify_access(key.access())["sub"], "user-alice")


class VerifyOnlyAppTests(_TempDbMixin, unittest.TestCase):
    """The desktop app as Electron starts it in production (verify_only + enforce)."""

    def setUp(self) -> None:
        self._setup_dbs()
        self.key = RenderKey()
        self.jwks = FakeJwks(self.key)
        self.dev_key_path = Path(self.base) / "devkey" / "dev_jwt_ed25519.pem"
        env = patch.dict(os.environ, {
            dv.MODE_ENV: "verify_only", dv.ISSUER_ENV: ISSUER, dv.JWKS_URL_ENV: JWKS_URL,
            ENFORCE_ENV: "enforce", "TASKPILOT_ENV": "development", "TASKPILOT_RUNTIME_MODE": "desktop",
            "TASKPILOT_JWT_DEV_KEY_PATH": str(self.dev_key_path), "LOCALAPPDATA": self.base,
        })
        env.start()
        self.addCleanup(env.stop)
        set_auth_service_for_testing(None)
        dv.set_desktop_verifier_for_testing(verifier(self.jwks))
        self.addCleanup(dv.set_desktop_verifier_for_testing, None)
        self.client = TestClient(main.build_app(load_auth_settings()))
        self.local_token = get_auth_token()

    def h(self, credential: Optional[str] = None) -> dict:
        headers = {"X-TaskPilot-Token": self.local_token}
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        return headers

    def test_no_token_issuing_routes_or_local_optimizer(self) -> None:
        for method, path in (("get", "/api/auth/jwks"), ("get", "/api/auth/capabilities"),
                             ("post", "/api/auth/desktop/otp/verify"), ("post", "/api/auth/desktop/refresh"),
                             ("post", "/api/auth/desktop/exchange"), ("post", "/api/auth/otp/request"),
                             ("post", "/optimize"), ("get", "/docs"), ("get", "/openapi.json")):
            with self.subTest(path=path):
                self.assertEqual(getattr(self.client, method)(path).status_code, 404)
        self.assertEqual(self.client.get("/").status_code, 200)  # supervisor health identity unchanged

    def test_never_builds_auth_service_or_dev_key(self) -> None:
        with self.assertRaises(RuntimeError):
            build_auth_service()
        with self.assertRaises(RuntimeError):
            get_auth_service()
        self.client.get("/conversion/history", headers=self.h(self.key.access()))
        self.assertFalse(self.dev_key_path.exists())
        self.assertFalse(self.dev_key_path.parent.exists())

    def test_render_tokens_authenticate_local_requests(self) -> None:
        self.assertEqual(self.client.get("/conversion/history", headers=self.h()).status_code, 401)
        self.assertEqual(self.client.get("/conversion/history", headers=self.h(self.key.access())).status_code, 200)
        self.assertEqual(self.client.get("/conversion/history", headers=self.h(self.key.lease())).status_code, 200)
        online = self.client.get("/local-data/legacy", headers=self.h(self.key.access())).json()
        offline = self.client.get("/local-data/legacy", headers=self.h(self.key.lease())).json()
        self.assertTrue(online["can_claim"])  # online identity (access token)
        self.assertFalse(offline["can_claim"])  # offline lease never counts as online

    def test_untrusted_tokens_are_rejected(self) -> None:
        dev_manager = EdDSAKeyManager(production_settings(jwt_private_key_pem=_pem(ed25519.Ed25519PrivateKey.generate()),
                                                          jwt_key_id="tp-dev-ed25519-abc"))
        forged = [
            RenderKey(kid=self.key.kid).access(),  # right kid, wrong key
            dev_manager.issue_desktop_access_jwt(user_id="u", email="e@x.y", session_id="s", ttl_seconds=900),
            self.key.custom(iss="https://evil.example.com"),
            self.key.custom(exp=int(time.time()) - 600, iat=int(time.time()) - 1500),
            "not-a-token",
        ]
        for token in forged:
            with self.subTest(token=token[:20]):
                self.assertEqual(self.client.get("/conversion/history", headers=self.h(token)).status_code, 401)

    def test_jwks_unavailable_fails_closed(self) -> None:
        offline = FakeJwks(self.key)
        offline.fail = True
        dv.set_desktop_verifier_for_testing(verifier(offline))
        self.assertEqual(self.client.get("/conversion/history", headers=self.h(self.key.access())).status_code, 401)
        self.assertIsNone(identity.resolve_credential(self.key.access()))

    def test_resolve_credential_methods(self) -> None:
        self.assertEqual(identity.resolve_credential(self.key.access()), identity.LocalIdentity("user-alice", identity.ACCESS))
        self.assertEqual(identity.resolve_credential(self.key.lease()), identity.LocalIdentity("user-alice", identity.OFFLINE_LEASE))

    def test_startup_requires_enforcement_and_configuration(self) -> None:
        settings = load_auth_settings()
        dv.set_desktop_verifier_for_testing(None)
        with patch.dict(os.environ, {ENFORCE_ENV: ""}):
            with self.assertRaises(RuntimeError):
                main.build_app(settings)
        with patch.dict(os.environ, {dv.JWKS_URL_ENV: ""}):
            with self.assertRaises(RuntimeError):
                main.build_app(settings)
        with patch.dict(os.environ, {dv.JWKS_URL_ENV: "http://api.taskpilot.com/api/auth/jwks"}):
            with self.assertRaises(RuntimeError):
                main.build_app(settings)
        with patch.dict(os.environ, {dv.MODE_ENV: "verify-only"}):
            with self.assertRaises(RuntimeError):
                main.build_app(settings)


class LocalModeRegressionTests(unittest.TestCase):
    def test_development_desktop_keeps_local_auth_and_optimizer(self) -> None:
        with patch.dict(os.environ, {dv.MODE_ENV: "local"}):
            app = main.build_app(load_auth_settings())
        paths = set(app.openapi()["paths"])  # route table only; no auth service is built
        self.assertIn("/optimize", paths)
        self.assertIn("/api/auth/jwks", paths)
        self.assertIn("/api/auth/desktop/refresh", paths)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(dv.MODE_ENV, None)
            self.assertEqual(dv.desktop_auth_mode(), "local")

    def test_cloud_mode_unaffected_by_desktop_mode_variable(self) -> None:
        with patch.dict(os.environ, {dv.MODE_ENV: "verify_only"}):
            app = main.build_app(production_settings())
        paths = set(app.openapi()["paths"])
        self.assertIn("/api/optimize", paths)
        self.assertIn("/api/auth/desktop/refresh", paths)


if __name__ == "__main__":
    unittest.main()
