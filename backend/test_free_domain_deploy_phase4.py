"""
Phase 4 — deployment on free service domains (https://<project>.vercel.app web app that
proxies /api/* to https://<service>.onrender.com).

Covers the two backend changes that deployment needs:
  * direct-to-API uploads with a short-lived, job-scoped upload token (so large files do not
    pass through the web host's proxy), without weakening session, CSRF, origin or user
    isolation rules;
  * a configurable token issuer (TASKPILOT_TOKEN_ISSUER) that desktop clients verify.

Everything runs in memory with synthetic data (see test_cloud_phase3); no real database,
user file, signing key or network service is touched.
"""

from __future__ import annotations

import dataclasses
import unittest

import jwt
from fastapi.testclient import TestClient

from auth.crypto import CLOUD_UPLOAD_AUDIENCE, EdDSAKeyManager
from auth.desktop_verify import ACCESS_AUDIENCE
from test_cloud_phase3 import ORIGIN, CloudPhase3Base, _auth_settings

API = "https://taskpilot-api.onrender.com"


class UploadTokenTests(CloudPhase3Base):
    def token_for(self, user, job_id: str, *, headers=None):
        return user["client"].post(f"/api/cloud/jobs/{job_id}/upload-token",
                                   headers=self._h(user) if headers is None else headers)

    def direct_put(self, token: str, job_id: str, name: str, data: bytes, *, origin: str = ORIGIN):
        # A fresh client: no cookies at all, exactly like fetch(..., {credentials: 'omit'}).
        client = TestClient(self.app)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"}
        if origin:
            headers["Origin"] = origin
        return client.put(f"/api/cloud/jobs/{job_id}/files", params={"name": name}, content=data, headers=headers)

    def test_token_uploads_into_its_own_job_without_cookie_or_csrf(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        r = self.token_for(self.alice, jid)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")
        body = r.json()
        self.assertEqual(body["expires_in"], self.settings.cloud_upload_token_ttl_seconds)
        claims = jwt.decode(body["upload_token"], options={"verify_signature": False})
        self.assertEqual((claims["aud"], claims["token_use"], claims["job"]), (CLOUD_UPLOAD_AUDIENCE, "cloud_upload", jid))
        self.assertNotIn("email", claims)

        put = self.direct_put(body["upload_token"], jid, "docs/notes.txt", b"hello\n" * 10)
        self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(self.job(self.alice, jid)["file_count"], 1)
        # The same limits still apply to direct uploads.
        big = self.direct_put(body["upload_token"], jid, "big.bin", b"x" * (self.MAX_FILE + 1))
        self.assertEqual(big.status_code, 413, big.text)

    def test_token_is_bound_to_one_job(self) -> None:
        a1 = self.create(self.alice, "organizer")["job_id"]
        a2 = self.create(self.alice, "organizer")["job_id"]
        b1 = self.create(self.bob, "organizer")["job_id"]
        token = self.token_for(self.alice, a1).json()["upload_token"]
        for other in (a2, b1, "no-such-job"):
            self.assertEqual(self.direct_put(token, other, "x.txt", b"x").status_code, 401, other)
        self.assertEqual(self.job(self.alice, a2)["file_count"], 0)
        self.assertEqual(self.job(self.bob, b1)["file_count"], 0)

    def test_tokens_only_for_own_jobs_and_only_with_csrf(self) -> None:
        b1 = self.create(self.bob, "organizer")["job_id"]
        self.assertEqual(self.token_for(self.alice, b1).status_code, 404)  # another user's job looks missing
        a1 = self.create(self.alice, "organizer")["job_id"]
        self.assertEqual(self.token_for(self.alice, a1, headers={"Origin": ORIGIN}).status_code, 403)  # no CSRF token
        evil = {"X-CSRF-Token": self.alice["csrf"], "Origin": "https://evil.example.com"}
        self.assertEqual(self.token_for(self.alice, a1, headers=evil).status_code, 403)
        self.assertEqual(TestClient(self.app).post(f"/api/cloud/jobs/{a1}/upload-token").status_code, 401)

    def test_token_is_not_a_session_credential(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        token = self.token_for(self.alice, jid).json()["upload_token"]
        client = TestClient(self.app)
        bearer = {"Authorization": f"Bearer {token}", "Origin": ORIGIN}
        for method, path in (("GET", f"/api/cloud/jobs/{jid}"), ("GET", "/api/cloud/jobs"), ("GET", "/api/auth/me"),
                             ("POST", f"/api/cloud/jobs/{jid}/analyze"), ("DELETE", f"/api/cloud/jobs/{jid}"),
                             ("POST", f"/api/cloud/jobs/{jid}/upload-token")):
            r = client.request(method, path, headers=bearer)
            self.assertEqual(r.status_code, 401, f"{method} {path}: {r.status_code}")

    def test_logout_and_disallowed_origin_stop_direct_uploads(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        token = self.token_for(self.alice, jid).json()["upload_token"]
        self.assertEqual(self.direct_put(token, jid, "a.txt", b"a", origin="https://evil.example.com").status_code, 403)
        self.assertEqual(self.direct_put(token, jid, "a.txt", b"a").status_code, 200)
        out = self.alice["client"].post("/api/auth/logout", headers=self._h(self.alice))
        self.assertEqual(out.status_code, 200, out.text)
        self.assertEqual(self.direct_put(token, jid, "b.txt", b"b").status_code, 401)

    def test_expired_forged_or_foreign_tokens_are_refused(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        sid = jwt.decode(self.token_for(self.alice, jid).json()["upload_token"], options={"verify_signature": False})["sid"]
        km = self.auth.key_manager
        base = dict(user_id=self.alice["id"], session_id=sid, job_id=jid, issuer=self.settings.token_issuer)
        expired = km.issue_cloud_upload_token(**base, ttl_seconds=-5)
        wrong_issuer = km.issue_cloud_upload_token(**{**base, "issuer": "https://evil.example.com"}, ttl_seconds=600)
        other_key = EdDSAKeyManager(_auth_settings(jwt_private_key_pem=None, jwt_dev_key_path=None))
        forged = other_key.issue_cloud_upload_token(**base, ttl_seconds=600)
        # A desktop access token has another audience: never an upload token.
        access = km.issue_desktop_access_jwt(user_id=self.alice["id"], email="a@example.com", session_id=sid,
                                             ttl_seconds=600, issuer=self.settings.token_issuer)
        for name, token in (("expired", expired), ("issuer", wrong_issuer), ("forged", forged),
                            ("access", access), ("garbage", "not-a-jwt")):
            self.assertEqual(self.direct_put(token, jid, f"{name}.txt", b"x").status_code, 401, name)
        self.assertEqual(self.job(self.alice, jid)["file_count"], 0)

    def test_session_upload_path_is_unchanged(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        self.upload(self.alice, jid, "a.txt", b"a")
        r = self.alice["client"].put(f"/api/cloud/jobs/{jid}/files", params={"name": "b.txt"}, content=b"b",
                                     headers={"Origin": ORIGIN, "Content-Type": "application/octet-stream"})
        self.assertEqual(r.status_code, 403)  # cookie without CSRF token is still refused

    def test_cors_preflight_allows_the_direct_upload(self) -> None:
        jid = self.create(self.alice, "organizer")["job_id"]
        r = TestClient(self.app).options(f"/api/cloud/jobs/{jid}/files", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["access-control-allow-origin"], ORIGIN)


class TokenIssuerTests(unittest.TestCase):
    def test_configured_issuer_is_signed_and_verified_everywhere(self) -> None:
        settings = dataclasses.replace(_auth_settings(), token_issuer=API, token_issuer_configured=True)
        km = EdDSAKeyManager(settings)
        from auth.service import AuthService
        from auth.db import SQLiteAuthRepository
        from auth.email_service import MockEmailProvider

        repo = SQLiteAuthRepository(":memory:")
        repo.apply_migrations()
        svc = AuthService(settings=settings, repo=repo, email_provider=MockEmailProvider(), key_manager=km,
                          google_verifier=None)
        token = km.issue_desktop_access_jwt(user_id="u", email="u@example.com", session_id="s", ttl_seconds=60,
                                            issuer=settings.token_issuer)
        jwks = km.jwks_document()
        # A desktop client verifies with the published keys and the API origin as issuer.
        claims = EdDSAKeyManager.verify_jwt_with_jwks(token, jwks, audience=ACCESS_AUDIENCE, issuer=API)
        self.assertEqual(claims["iss"], API)
        with self.assertRaises(jwt.InvalidIssuerError):
            EdDSAKeyManager.verify_jwt_with_jwks(token, jwks, audience=ACCESS_AUDIENCE, issuer="https://api.taskpilot.com")
        # The service checks the configured issuer, not the development label.
        with self.assertRaises(jwt.InvalidIssuerError):
            svc.authenticate_bearer_jwt(km.issue_desktop_access_jwt(
                user_id="u", email="u@example.com", session_id="s", ttl_seconds=60, issuer="https://api.taskpilot.com"))
        # Upload tokens never pass as desktop access tokens.
        upload = km.issue_cloud_upload_token(user_id="u", session_id="s", job_id="j", ttl_seconds=60, issuer=API)
        with self.assertRaises(jwt.InvalidAudienceError):
            EdDSAKeyManager.verify_jwt_with_jwks(upload, jwks, audience=ACCESS_AUDIENCE, issuer=API)

    def test_loader(self) -> None:
        from test_production_hardening_phase4 import clean_env
        from auth.config import DEFAULT_TOKEN_ISSUER, load_auth_settings

        with clean_env():
            dev = load_auth_settings()
        self.assertEqual((dev.token_issuer, dev.token_issuer_configured), (DEFAULT_TOKEN_ISSUER, False))
        with clean_env(TASKPILOT_TOKEN_ISSUER=API + "/"):
            cfg = load_auth_settings()
        self.assertEqual((cfg.token_issuer, cfg.token_issuer_configured), (API, True))
        with clean_env(TASKPILOT_TOKEN_ISSUER="CHANGE_ME"):
            self.assertFalse(load_auth_settings().token_issuer_configured)


if __name__ == "__main__":
    unittest.main()
