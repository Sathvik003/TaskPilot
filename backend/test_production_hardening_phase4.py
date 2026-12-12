"""
Phase 4 (step 2) — production hardening.

Covers the strict staging/production startup checks, the cloud API security headers, the
sandboxed conversion runner, upload quotas / storage bounds and LibreOffice per-job
profiles. Synthetic data only: throw-away key pairs, in-memory databases, temp folders.
No real secret, database, signing key or user file is read or written.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

import main
from auth import config as auth_config
from auth.config import AuthSettings, load_auth_settings
from auth.crypto import EdDSAKeyManager
from cloud import sandbox
from cloud.config import CloudSettings
from cloud.repository import CloudJobRepository
from cloud.service import CloudService
from cloud.storage import UploadRejected
from security_headers import HSTS_VALUE


def _pem() -> str:
    return ed25519.Ed25519PrivateKey.generate().private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


_KEEP_ENV = ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "SYSTEMROOT", "PATH", "TEMP", "TMP", "TMPDIR")


def clean_env(**values: str):
    """Only home/system path variables plus `values`: no real configuration or secrets leak in."""
    keep = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    return patch.dict(os.environ, {**keep, **values}, clear=True)


def _base() -> Dict[str, Any]:
    with clean_env():
        base = load_auth_settings()
    return {f.name: getattr(base, f.name) for f in dataclasses.fields(base)}


# Free service domains (no custom domain): the web app proxies /api/* to the API.
WEB = "https://taskpilot-web.vercel.app"
API_HOST = "taskpilot-api.onrender.com"
API = f"https://{API_HOST}"


def production_settings(**overrides: Any) -> AuthSettings:
    """A configuration that satisfies every production rule (all values synthetic)."""
    data = _base()
    data.update(
        env="production",
        runtime_mode="cloud",
        database_url="postgresql://tp:synthetic@db.internal:5432/taskpilot",
        email_mode="resend",
        resend_api_key="re_synthetic_test_key_000000000000",
        resend_from_email="TaskPilot <no-reply@taskpilot.com>",
        gmail_smtp_user=None,
        gmail_app_password=None,
        google_client_id="1234567890-synthetic.apps.googleusercontent.com",
        google_client_secret="synthetic-google-client-secret",
        google_redirect_uri=f"{WEB}/api/auth/google/callback",
        jwt_private_key_pem=_pem(),
        jwt_key_id="tp-ed25519-2027-01",
        jwt_dev_key_path=None,
        jwt_private_key_path=None,
        otp_pepper="o" * 40,
        csrf_secret="c" * 40,
        oauth_state_secret="s" * 40,
        oauth_state_secret_configured=True,
        test_ephemeral_secrets=False,
        cookie_secure=True,
        cookie_domain=None,
        cookie_name="__Host-tp_web_session",
        cors_allowed_origins=(WEB,),
        trusted_hosts=(API_HOST,),
        web_app_base_url=WEB,
        trusted_proxy_hops=1,
        token_issuer=API,
        token_issuer_configured=True,
    )
    data.update(overrides)
    return AuthSettings(**data)


class ProductionValidationTests(unittest.TestCase):
    def test_complete_configuration_passes(self) -> None:
        cfg = production_settings()
        self.assertEqual(cfg.production_problems(), [])
        cfg.validate_for_startup()
        production_settings(env="staging").validate_for_startup()
        # A callback served directly by the API host is still allowed.
        production_settings(google_redirect_uri=f"{API}/api/auth/google/callback").validate_for_startup()
        # A later custom domain (both hosts on one registrable domain) may share a cookie.
        production_settings(
            cookie_name="tp_web_session", cookie_domain=".taskpilot.com",
            cors_allowed_origins=("https://app.taskpilot.com",), web_app_base_url="https://app.taskpilot.com",
            trusted_hosts=("api.taskpilot.com",), token_issuer="https://api.taskpilot.com",
            google_redirect_uri="https://api.taskpilot.com/api/auth/google/callback",
        ).validate_for_startup()

    def assertRejected(self, needle: str, **overrides: Any) -> None:
        cfg = production_settings(**overrides)
        with self.assertRaises(RuntimeError) as ctx:
            cfg.validate_for_startup()
        self.assertIn(needle, str(ctx.exception))

    def test_each_rule(self) -> None:
        cases = [
            ("DATABASE_URL", {"database_url": None}),
            ("PostgreSQL", {"database_url": "sqlite:///x.db"}),
            ("TASKPILOT_OAUTH_STATE_SECRET", {"oauth_state_secret_configured": False}),
            ("at least 32", {"csrf_secret": "short-secret"}),
            ("must all differ", {"csrf_secret": "o" * 40}),
            ("TASKPILOT_OTP_PEPPER", {"test_ephemeral_secrets": True}),
            ("TASKPILOT_JWT_PRIVATE_KEY_PEM", {"jwt_private_key_pem": None}),
            ("development signing key", {"jwt_private_key_path": "/run/secrets/dev_jwt_ed25519.pem"}),
            ("development key id", {"jwt_key_id": "tp-dev-ed25519-abc"}),
            ("TASKPILOT_EMAIL_MODE", {"email_mode": "mock"}),
            ("TASKPILOT_EMAIL_MODE", {"resend_api_key": "CHANGE_ME"}),
            ("GOOGLE_OAUTH_CLIENT_ID", {"google_client_id": "CHANGE_ME"}),
            ("GOOGLE_OAUTH_CLIENT_SECRET", {"google_client_secret": ""}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": f"http://{API_HOST}/api/auth/google/callback"}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": "http://taskpilot-web.vercel.app/api/auth/google/callback"}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": "https://evil.example.com/api/auth/google/callback"}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": "https://other-project.vercel.app/api/auth/google/callback"}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": f"{WEB}/callback"}),
            ("GOOGLE_OAUTH_REDIRECT_URI", {"google_redirect_uri": f"{WEB}/api/auth/google/callback?x=1"}),
            ("CORS_ALLOWED_ORIGINS", {"cors_allowed_origins": ()}),
            ("https origins", {"cors_allowed_origins": (WEB, "http://localhost:5173")}),
            ("https origins", {"cors_allowed_origins": ("http://taskpilot-web.vercel.app",)}),
            ("https origins", {"cors_allowed_origins": ("https://*.vercel.app",)}),
            ("WEB_APP_BASE_URL must be an https", {"web_app_base_url": "http://taskpilot-web.vercel.app"}),
            ("listed in CORS_ALLOWED_ORIGINS", {"web_app_base_url": "https://other-project.vercel.app",
                                                "google_redirect_uri": f"{API}/api/auth/google/callback"}),
            ("TRUSTED_HOSTS", {"trusted_hosts": ()}),
            ("TRUSTED_HOSTS must list", {"trusted_hosts": (API_HOST, "localhost")}),
            ("TRUSTED_HOSTS must list", {"trusted_hosts": ("*",)}),
            ("TASKPILOT_TOKEN_ISSUER", {"token_issuer_configured": False}),
            ("TASKPILOT_TOKEN_ISSUER must be", {"token_issuer": "https://api.taskpilot.com"}),
            ("TASKPILOT_TOKEN_ISSUER must be", {"token_issuer": f"http://{API_HOST}"}),
            ("TASKPILOT_TOKEN_ISSUER must be", {"token_issuer": f"{API}/api"}),
            ("TASKPILOT_TOKEN_ISSUER must be", {"token_issuer": WEB}),
            ("TASKPILOT_COOKIE_SECURE", {"cookie_secure": False}),
            ("TASKPILOT_COOKIE_DOMAIN", {"cookie_domain": ".example.com"}),
            # vercel.app / onrender.com are public suffixes: a cookie can never span them.
            ("TASKPILOT_COOKIE_DOMAIN", {"cookie_domain": ".onrender.com"}),
            ("TASKPILOT_COOKIE_DOMAIN", {"cookie_domain": ".vercel.app"}),
            ("TASKPILOT_COOKIE_DOMAIN", {"cookie_domain": API_HOST}),
            ("__Host-", {"cookie_domain": API_HOST, "cookie_name": "__Host-x"}),
        ]
        for needle, overrides in cases:
            with self.subTest(needle=needle, overrides=overrides):
                self.assertRejected(needle, **overrides)

    def test_messages_never_contain_secret_values(self) -> None:
        cfg = production_settings(csrf_secret="tiny-but-secret", resend_api_key="re_secret_value_should_not_leak")
        message = " ".join(cfg.production_problems())
        self.assertNotIn("tiny-but-secret", message)
        self.assertNotIn("re_secret_value_should_not_leak", message)

    def test_loader_adds_no_local_defaults_in_production(self) -> None:
        env = {"TASKPILOT_ENV": "production", "CORS_ALLOWED_ORIGINS": "https://app.taskpilot.com",
               "TRUSTED_HOSTS": "api.taskpilot.com", "TASKPILOT_OTP_PEPPER": "p" * 40}
        with clean_env(**env):
            cfg = load_auth_settings()
        self.assertEqual(cfg.cors_allowed_origins, ("https://app.taskpilot.com",))
        self.assertEqual(cfg.trusted_hosts, ("api.taskpilot.com",))
        self.assertFalse(cfg.oauth_state_secret_configured)  # fell back to the pepper
        self.assertIsNone(cfg.jwt_dev_key_path)  # never a development key outside development
        self.assertTrue(cfg.cookie_secure)
        # development keeps its local defaults
        with clean_env(TASKPILOT_ENV="development"):
            dev = load_auth_settings()
        self.assertIn("http://localhost:5173", dev.cors_allowed_origins)
        self.assertIn("localhost", dev.trusted_hosts)

    def test_key_path_is_recorded_for_the_dev_key_check(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="tp_p4_key_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        key_file = tmp / "dev_jwt_ed25519.pem"
        key_file.write_text(_pem(), encoding="ascii")
        with clean_env(TASKPILOT_ENV="production", TASKPILOT_JWT_PRIVATE_KEY_PATH=str(key_file)):
            cfg = load_auth_settings()
        self.assertEqual(cfg.jwt_private_key_path, str(key_file))
        self.assertIn("TASKPILOT_JWT_PRIVATE_KEY_PATH must not be the development signing key", cfg.production_problems())

    def test_signing_key_is_never_generated_in_production(self) -> None:
        for env in ("production", "staging"):
            with self.assertRaises(RuntimeError):
                EdDSAKeyManager(production_settings(env=env, jwt_private_key_pem=None))
        self.assertIsNone(auth_config.resolve_dev_jwt_key_path("production", False))
        self.assertIsNone(auth_config.resolve_dev_jwt_key_path("staging", False))


class SecurityHeaderTests(unittest.TestCase):
    def _cloud_client(self, settings: AuthSettings) -> TestClient:
        return TestClient(main.build_app(settings), base_url=API)

    def test_cloud_api_headers_and_hsts_in_production(self) -> None:
        client = self._cloud_client(production_settings())
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        h = r.headers
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["referrer-policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        self.assertEqual(h["strict-transport-security"], HSTS_VALUE)
        self.assertEqual(h["cross-origin-resource-policy"], "same-site")
        # Per-user answers are never cached, also not by the web host's proxy.
        self.assertEqual(h["cache-control"], "no-store")
        # The public JWKS keeps its own caching.
        self.assertEqual(client.get("/api/auth/jwks").headers["cache-control"], "public, max-age=300")
        # rejected hosts get the headers too (middleware is outermost)
        bad = TestClient(main.build_app(production_settings()), base_url="https://evil.example.com").get("/health")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.headers["x-frame-options"], "DENY")

    def test_no_api_docs_in_production(self) -> None:
        client = self._cloud_client(production_settings())
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(client.get(path).status_code, 404, path)

    def test_cors_preflight_unchanged(self) -> None:
        client = self._cloud_client(production_settings())
        ok = client.options("/api/cloud/jobs", headers={"Origin": WEB, "Access-Control-Request-Method": "POST",
                                                        "Access-Control-Request-Headers": "x-csrf-token,content-type"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.headers["access-control-allow-origin"], WEB)
        self.assertEqual(ok.headers["access-control-allow-credentials"], "true")
        bad = client.options("/api/cloud/jobs", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"})
        self.assertNotIn("access-control-allow-origin", bad.headers)

    def test_development_cloud_has_no_hsts_and_desktop_is_unchanged(self) -> None:
        dev_cloud = TestClient(main.build_app(dataclasses.replace(load_auth_settings(), runtime_mode="cloud")))
        h = dev_cloud.get("/health").headers
        self.assertNotIn("strict-transport-security", h)
        self.assertEqual(h["x-content-type-options"], "nosniff")
        desktop = TestClient(main.build_app(dataclasses.replace(load_auth_settings(), runtime_mode="desktop")))
        dh = desktop.get("/health").headers
        for name in ("x-frame-options", "content-security-policy", "strict-transport-security"):
            self.assertNotIn(name, dh)
        self.assertEqual(desktop.get("/openapi.json").status_code, 200)

    def test_route_headers_take_precedence(self) -> None:
        from fastapi import FastAPI
        from fastapi.responses import PlainTextResponse

        from security_headers import SecurityHeadersMiddleware

        app = FastAPI()

        @app.get("/x")
        def x():
            return PlainTextResponse("x", headers={"Content-Security-Policy": "sandbox"})

        app.add_middleware(SecurityHeadersMiddleware, hsts=False)
        r = TestClient(app).get("/x")
        self.assertEqual(r.headers.get_list("content-security-policy"), ["sandbox"])


class SandboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tp_p4_sbx_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.out = self.tmp / "output"
        self.out.mkdir()

    def _png(self) -> Path:
        from PIL import Image

        p = self.tmp / "input" / "red.png"
        p.parent.mkdir(exist_ok=True)
        Image.new("RGB", (6, 6), (200, 10, 10)).save(p, format="PNG")
        return p

    def test_converts_in_a_child_process(self) -> None:
        src = self._png()
        res = sandbox.run_conversion({"op": "item", "source": str(src), "source_format": "PNG", "target": "JPG",
                                      "mode": None, "out_dir": str(self.out), "reserved": []}, work_dir=self.work)
        out = Path(res["output"])
        self.assertEqual(out.parent.resolve(), self.out.resolve())
        self.assertTrue(out.read_bytes().startswith(b"\xff\xd8"))
        # request/result files are removed; profile with macros disabled is in place
        self.assertEqual(sorted(p.name for p in (self.work / "tmp").iterdir()), [])
        xcu = (self.work / "lo-profile" / "user" / "registrymodifications.xcu").read_text(encoding="utf-8")
        self.assertIn('"DisableMacrosExecution"', xcu)
        self.assertIn("<value>true</value>", xcu)

    def test_child_environment_has_no_secrets(self) -> None:
        secret_env = {"DATABASE_URL": "postgresql://secret", "TASKPILOT_JWT_PRIVATE_KEY_PEM": "secret",
                      "GEMINI_API_KEY": "secret", "RESEND_API_KEY": "secret", "TASKPILOT_CSRF_SECRET": "secret",
                      "PATH": os.environ.get("PATH", "")}
        with patch.dict(os.environ, secret_env, clear=False):
            env = sandbox.child_environment(sandbox.prepare_work_dir(self.work), sandbox.SandboxLimits())
        for name in ("DATABASE_URL", "TASKPILOT_JWT_PRIVATE_KEY_PEM", "GEMINI_API_KEY", "RESEND_API_KEY", "TASKPILOT_CSRF_SECRET"):
            self.assertNotIn(name, env)
        self.assertNotIn("secret", " ".join(env.values()))
        self.assertTrue(env["HOME"].startswith(str(self.work)))
        self.assertTrue(env["TMPDIR"].startswith(str(self.work)))

    def _fake_child(self, body: str) -> Path:
        script = self.tmp / "fake_child.py"
        script.write_text(textwrap.dedent(body), encoding="utf-8")
        return script

    def test_timeout_kills_the_process(self) -> None:
        marker = self.tmp / "still-running.txt"
        script = self._fake_child(f"""
            import time, pathlib
            time.sleep(30)
            pathlib.Path({str(marker)!r}).write_text("x")
        """)
        with patch.object(sandbox, "CHILD_SCRIPT", script):
            started = time.monotonic()
            with self.assertRaises(sandbox.SandboxError) as ctx:
                sandbox.run_conversion({"op": "item"}, work_dir=self.work, limits=sandbox.SandboxLimits(timeout_seconds=2))
        self.assertIn("timed out", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 20)
        time.sleep(1)
        self.assertFalse(marker.exists())

    def test_child_without_result_is_an_error(self) -> None:
        with patch.object(sandbox, "CHILD_SCRIPT", self._fake_child("raise SystemExit(3)\n")):
            with self.assertRaises(sandbox.SandboxError):
                sandbox.run_conversion({"op": "item"}, work_dir=self.work)

    def test_failed_conversion_reports_class_only(self) -> None:
        bogus = self.tmp / "input" / "not-an-image.png"
        bogus.parent.mkdir(exist_ok=True)
        bogus.write_bytes(b"definitely not a PNG")
        with self.assertRaises(sandbox.SandboxError) as ctx:
            sandbox.run_conversion({"op": "item", "source": str(bogus), "source_format": "PNG", "target": "JPG",
                                    "mode": None, "out_dir": str(self.out), "reserved": []}, work_dir=self.work)
        self.assertNotIn(str(self.tmp), str(ctx.exception))
        self.assertEqual(list(self.out.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "resource limits apply on Linux only")
    def test_resource_limits_are_applied_on_linux(self) -> None:
        probe = textwrap.dedent("""
            import resource, sys
            sys.path.insert(0, sys.argv[1])
            from cloud.convert_child import _apply_limits
            _apply_limits()
            for name in ("RLIMIT_AS", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_CORE", "RLIMIT_CPU"):
                print(name, resource.getrlimit(getattr(resource, name))[0])
        """)
        env = {"PATH": os.environ.get("PATH", ""), "TASKPILOT_SANDBOX_MAX_MEMORY_MB": "1024",
               "TASKPILOT_SANDBOX_MAX_OUTPUT_MB": "64", "TASKPILOT_SANDBOX_MAX_OPEN_FILES": "128",
               "TASKPILOT_SANDBOX_CPU_SECONDS": "30"}
        out = subprocess.run([sys.executable, "-I", "-c", probe, str(sandbox.BACKEND_DIR)], env=env,
                             capture_output=True, text=True, check=True).stdout
        values = dict(line.split() for line in out.splitlines())
        self.assertEqual(int(values["RLIMIT_AS"]), 1024 * 1024 * 1024)
        self.assertEqual(int(values["RLIMIT_FSIZE"]), 64 * 1024 * 1024)
        self.assertEqual(int(values["RLIMIT_NOFILE"]), 128)
        self.assertEqual(int(values["RLIMIT_CORE"]), 0)
        self.assertEqual(int(values["RLIMIT_CPU"]), 30)

    def test_libreoffice_gets_a_per_job_profile_only_when_sandboxed(self) -> None:
        from conversion.conversion_service import _soffice_command

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TASKPILOT_LO_PROFILE_DIR", None)
            self.assertEqual(_soffice_command("soffice", "--headless"), ["soffice", "--headless"])
        with patch.dict(os.environ, {"TASKPILOT_LO_PROFILE_DIR": str(self.work / "lo-profile")}):
            cmd = _soffice_command("soffice", "--headless")
        self.assertEqual(cmd[0], "soffice")
        self.assertTrue(cmd[1].startswith("-env:UserInstallation=file:"))
        self.assertIn("lo-profile", cmd[1])


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


async def _chunks(data: bytes):
    yield data


class QuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tp_p4_quota_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = _Clock()

    def _svc(self, **overrides: Any) -> CloudService:
        cfg = dict(storage_root=self.tmp, job_ttl_seconds=3600, sweep_interval_seconds=600, max_file_bytes=1000,
                   max_batch_bytes=5000, max_files_per_job=50, max_active_jobs_per_user=10, sqlite_path=":memory:",
                   database_url=None, max_storage_bytes=10_000, daily_upload_bytes_per_user=2500)
        cfg.update(overrides)
        repo = CloudJobRepository(sqlite_path=":memory:")
        repo.apply_migrations()
        self.addCleanup(repo.close)
        return CloudService(settings=CloudSettings(**cfg), repo=repo, now_fn=self.clock, run_inline=True)

    def _up(self, svc: CloudService, user: str, job: str, name: str, size: int):
        return asyncio.run(svc.upload(user_id=user, job_id=job, raw_name=name, content_length=size, chunks=_chunks(b"x" * size)))

    def test_daily_upload_allowance_survives_deletion_and_resets_after_24h(self) -> None:
        svc = self._svc()
        alice, bob = str(uuid.uuid4()), str(uuid.uuid4())
        j1 = svc.create_job(user_id=alice, kind="organizer")["job_id"]
        self._up(svc, alice, j1, "a.bin", 1000)
        self._up(svc, alice, j1, "b.bin", 1000)
        with self.assertRaises(UploadRejected) as ctx:
            self._up(svc, alice, j1, "c.bin", 600)
        self.assertEqual(ctx.exception.status, 429)
        svc.delete_job(user_id=alice, job_id=j1)  # deleting files does not refill the allowance
        j2 = svc.create_job(user_id=alice, kind="organizer")["job_id"]
        with self.assertRaises(UploadRejected):
            self._up(svc, alice, j2, "c.bin", 600)
        self._up(svc, alice, j2, "small.bin", 500)  # exactly up to the allowance
        jb = svc.create_job(user_id=bob, kind="organizer")["job_id"]
        self._up(svc, bob, jb, "b.bin", 1000)  # per user
        self.clock.now += timedelta(hours=25)
        j3 = svc.create_job(user_id=alice, kind="organizer")["job_id"]
        self._up(svc, alice, j3, "next-day.bin", 1000)

    def test_total_storage_is_bounded(self) -> None:
        svc = self._svc(max_storage_bytes=2500, daily_upload_bytes_per_user=10**9)
        users = [str(uuid.uuid4()) for _ in range(3)]
        jobs = [svc.create_job(user_id=u, kind="organizer")["job_id"] for u in users]
        self._up(svc, users[0], jobs[0], "a.bin", 1000)
        self._up(svc, users[1], jobs[1], "b.bin", 1000)
        with self.assertRaises(UploadRejected) as ctx:
            self._up(svc, users[2], jobs[2], "c.bin", 600)
        self.assertEqual(ctx.exception.status, 507)
        self.assertEqual(list((svc.storage.area(users[2], jobs[2], "input")).iterdir()), [])
        svc.delete_job(user_id=users[0], job_id=jobs[0])  # freeing storage makes room again
        self._up(svc, users[2], jobs[2], "c.bin", 600)

    def test_conversion_runs_through_the_sandbox(self) -> None:
        from PIL import Image

        svc = self._svc(max_file_bytes=10**6, max_batch_bytes=10**6, daily_upload_bytes_per_user=10**7, max_storage_bytes=10**8)
        user = str(uuid.uuid4())
        jid = svc.create_job(user_id=user, kind="converter")["job_id"]
        buf = io.BytesIO()
        Image.new("RGB", (5, 5), (1, 2, 3)).save(buf, format="PNG")
        self._up_bytes(svc, user, jid, "pic.png", buf.getvalue())
        with patch("cloud.sandbox.run_conversion", wraps=sandbox.run_conversion) as spy:
            svc.start_conversion(user_id=user, job_id=jid, target_format="JPG", conversion_mode=None)
        self.assertEqual(spy.call_count, 1)
        job = svc.public_job(svc.get_job(user_id=user, job_id=jid))
        self.assertEqual(job["status"], "COMPLETED")
        self.assertEqual([o["name"] for o in job["outputs"]], ["pic.jpg"])
        self.assertTrue((svc.storage.job_dir(user, jid) / "work" / "lo-profile").is_dir())
        svc.delete_job(user_id=user, job_id=jid)
        self.assertFalse(svc.storage.job_dir(user, jid).exists())  # work folder goes with the job

    def _up_bytes(self, svc: CloudService, user: str, job: str, name: str, data: bytes):
        return asyncio.run(svc.upload(user_id=user, job_id=job, raw_name=name, content_length=len(data), chunks=_chunks(data)))


@unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"), "LibreOffice is not installed here")
class LibreOfficeSandboxTests(unittest.TestCase):
    def test_docx_to_pdf_in_the_sandbox(self) -> None:
        import docx

        tmp = Path(tempfile.mkdtemp(prefix="tp_p4_lo_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        src = tmp / "input" / "letter.docx"
        src.parent.mkdir()
        d = docx.Document()
        d.add_heading("Synthetic test document", level=1)
        d.add_paragraph("Generated for the TaskPilot Phase 4 sandbox test.")
        d.save(src)
        out = tmp / "output"
        out.mkdir()
        res = sandbox.run_conversion({"op": "item", "source": str(src), "source_format": "DOCX", "target": "PDF",
                                      "mode": None, "out_dir": str(out), "reserved": []}, work_dir=tmp / "work")
        pdf = Path(res["output"])
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        # LibreOffice used the job's own profile, not a shared one
        created = [p for p in (tmp / "work" / "lo-profile" / "user").iterdir() if p.name != "registrymodifications.xcu"]
        self.assertTrue(created, "LibreOffice did not use the per-job profile")
        xcu = (tmp / "work" / "lo-profile" / "user" / "registrymodifications.xcu").read_text(encoding="utf-8")
        self.assertIn("DisableMacrosExecution", xcu)  # our settings survived LibreOffice's own writes


if __name__ == "__main__":
    unittest.main()
