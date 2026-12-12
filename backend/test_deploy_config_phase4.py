"""
Phase 4 (step 4) — deployment configuration.

  * render.yaml: a zero-cost Blueprint (Render Free web service only: no Render database, disk,
    pre-deploy command or paid plan); every secret comes from Render (generateValue / sync:
    false), the fixed values plus synthetic secrets pass the production startup checks, and the
    service migrates itself at start-up under the migration lock (TASKPILOT_DB_MIGRATIONS=startup).
  * frontend/vercel.json: build output, SPA fallback, security headers and a CSP that allows
    the API origin without wildcards or unsafe sources.
  * Dockerfile: the production stage is the default (last) build stage.
  * db_migrations.py on a DISPOSABLE PostgreSQL cluster: applies each migration once (also
    for two overlapping runs), --check, external mode refuses a stale schema, output never
    contains the database URL.

Synthetic data only; never connects to any database other than the throw-away cluster.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg

import db_migrations
from auth.config import load_auth_settings
from auth.dependencies import build_auth_service
from cloud import repository as cloud_repository
from test_cloud_postgres_phase3 import PG18_BIN, _EXE, _free_port, _socket_opt
from test_production_hardening_phase4 import _pem, clean_env, production_settings

BACKEND = Path(__file__).resolve().parent
REPO = BACKEND.parent
RENDER_YAML = REPO / "render.yaml"
VERCEL_JSON = REPO / "frontend" / "vercel.json"

SECRET_KEYS = {
    "DATABASE_URL", "TASKPILOT_OTP_PEPPER", "TASKPILOT_CSRF_SECRET", "TASKPILOT_OAUTH_STATE_SECRET",
    "TASKPILOT_JWT_PRIVATE_KEY_PEM", "GOOGLE_OAUTH_CLIENT_SECRET", "RESEND_API_KEY", "GEMINI_API_KEY",
}


def _render_env_vars() -> dict:
    """Minimal reader for render.yaml's envVars (no YAML dependency in the image)."""
    entries, current = {}, None
    for raw in RENDER_YAML.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].rstrip()
        m = re.match(r"^\s*- key:\s*(\S+)$", line)
        if m:
            current = entries.setdefault(m.group(1), {})
            continue
        m = re.match(r"^\s+(value|sync|generateValue|fromDatabase):\s*(.*)$", line)
        if m and current is not None:
            current[m.group(1)] = m.group(2).strip().strip('"')
        elif re.match(r"^\S", line) or re.match(r"^\s{4}\w", line):
            current = None
    return entries


@unittest.skipUnless(RENDER_YAML.is_file(), "render.yaml is outside this copy of the backend")
class RenderBlueprintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = RENDER_YAML.read_text(encoding="utf-8")
        self.env = _render_env_vars()

    def test_service_shape(self) -> None:
        for needle in ("runtime: docker", "rootDir: backend", "dockerfilePath: ./Dockerfile",
                       "healthCheckPath: /health", "numInstances: 1", 'autoDeployTrigger: "off"'):
            self.assertIn(needle, self.text)
        code = "\n".join(l.split("#")[0] for l in self.text.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("dockerCommand", code)  # the image's single-worker CMD is used

    def test_zero_cost_blueprint(self) -> None:
        code = "\n".join(l.split("#")[0].rstrip() for l in self.text.splitlines() if not l.lstrip().startswith("#"))
        # Exactly one service, explicitly on the Free plan (omitting plan means a paid size).
        self.assertEqual(re.findall(r"^\s+plan:\s*(\S+)", code, flags=re.M), ["free"])
        self.assertEqual(len(re.findall(r"^\s+- type:", code, flags=re.M)), 1)
        self.assertIn("type: web", code)
        # Nothing that is paid-only or creates billable resources.
        for paid in ("databases:", "preDeployCommand", "disk:", "scaling:", "maxShutdownDelaySeconds",
                     "previews:", "fromDatabase", "type: pserv", "type: worker", "type: cron", "type: keyvalue"):
            self.assertNotIn(paid, code, paid)
        self.assertEqual(self.env["DATABASE_URL"], {"sync": "false"})  # Neon, entered in the dashboard
        self.assertEqual(self.env["TASKPILOT_DB_MIGRATIONS"]["value"], "startup")
        # Free-tier sizing is explicit.
        self.assertEqual(self.env["TASKPILOT_CLOUD_MAX_CONCURRENT_JOBS"]["value"], "1")
        self.assertEqual(self.env["TASKPILOT_DB_POOL_MIN_SIZE"]["value"], "0")
        self.assertEqual(self.env["TASKPILOT_EMAIL_MODE"]["value"], "resend")
        self.assertEqual(self.env["TASKPILOT_OUTBOUND_SMTP_BLOCKED"]["value"], "true")

    def test_secrets_never_have_literal_values(self) -> None:
        for key in SECRET_KEYS:
            self.assertIn(key, self.env, key)
            self.assertNotIn("value", self.env[key], f"{key} must not have a value in render.yaml")
            self.assertTrue({"sync", "generateValue", "fromDatabase"} & set(self.env[key]), key)
        for pattern in (r"BEGIN [A-Z ]*PRIVATE KEY", r"postgres(ql)?://", r"\bre_[A-Za-z0-9]{8,}", r"GOCSPX-", r"AIza[0-9A-Za-z_-]{20,}"):
            self.assertIsNone(re.search(pattern, self.text), pattern)

    def test_service_runs_production_cloud_mode(self) -> None:
        self.assertEqual(self.env["TASKPILOT_DB_MIGRATIONS"]["value"], "startup")
        self.assertEqual(self.env["TASKPILOT_ENV"]["value"], "production")
        self.assertEqual(self.env["TASKPILOT_RUNTIME_MODE"]["value"], "cloud")

    def test_blueprint_values_pass_production_validation(self) -> None:
        values = {k: v["value"] for k, v in self.env.items() if "value" in v}
        synthetic = {
            # A Neon-style direct (non-pooler) connection string with TLS required.
            "DATABASE_URL": "postgresql://tp:synthetic@ep-synthetic-000000.ap-southeast-1.aws.neon.tech/taskpilot?sslmode=require",
            "TASKPILOT_OTP_PEPPER": "p" * 44, "TASKPILOT_CSRF_SECRET": "c" * 44,
            "TASKPILOT_OAUTH_STATE_SECRET": "s" * 44,
            # Free service domains: the addresses configure-deployment.mjs prints.
            "WEB_APP_BASE_URL": "https://taskpilot-web.vercel.app",
            "CORS_ALLOWED_ORIGINS": "https://taskpilot-web.vercel.app",
            "GOOGLE_OAUTH_REDIRECT_URI": "https://taskpilot-web.vercel.app/api/auth/google/callback",
            "TRUSTED_HOSTS": "taskpilot-api.onrender.com",
            "TASKPILOT_TOKEN_ISSUER": "https://taskpilot-api.onrender.com",
            "TASKPILOT_JWT_PRIVATE_KEY_PEM": _pem(), "TASKPILOT_JWT_KEY_ID": "tp-ed25519-2027-01",
            "GOOGLE_OAUTH_CLIENT_ID": "1234567890-synthetic.apps.googleusercontent.com",
            "GOOGLE_OAUTH_CLIENT_SECRET": "synthetic-google-secret",
            "RESEND_API_KEY": "re_synthetic_test_key_000000000000", "RESEND_FROM_EMAIL": "TaskPilot <no-reply@taskpilot.com>",
            "GEMINI_API_KEY": "synthetic-gemini-key",
        }
        self.assertEqual(set(synthetic) - set(self.env), set(), "every dashboard value is declared")
        with clean_env(**values, **synthetic):
            cfg = load_auth_settings()
            self.assertEqual(cfg.production_problems(), [])
            self.assertEqual(cfg.trusted_proxy_hops, 1)
            # Host-only __Host- session cookie, first-party on the web origin via the proxy.
            self.assertEqual(cfg.cookie_name, "__Host-tp_web_session")
            self.assertIsNone(cfg.cookie_domain)
            self.assertTrue(cfg.cookie_secure)
            self.assertEqual(cfg.token_issuer, "https://taskpilot-api.onrender.com")
        # A public database host without TLS is refused; so is Gmail SMTP (blocked on Render Free).
        no_tls = synthetic["DATABASE_URL"].split("?")[0]
        with clean_env(**values, **{**synthetic, "DATABASE_URL": no_tls}):
            self.assertIn("DATABASE_URL for a database reached over the internet must require TLS "
                          "(sslmode=require or verify-full)", load_auth_settings().production_problems())
        gmail = {"TASKPILOT_EMAIL_MODE": "gmail", "GMAIL_SMTP_USER": "sender@example.com", "GMAIL_APP_PASSWORD": "a" * 16}
        with clean_env(**{**values, **gmail}, **synthetic):
            cfg = load_auth_settings()
            self.assertTrue(cfg.outbound_smtp_blocked)
            self.assertIn("blocks outbound SMTP", cfg.email_delivery_problem())
            self.assertNotEqual(cfg.production_problems(), [])
        # Hosts are listed explicitly, never by wildcard.
        with clean_env(**values, **{**synthetic, "TRUSTED_HOSTS": "*.onrender.com"}):
            self.assertNotEqual(load_auth_settings().production_problems(), [])
        # Every deployment address is entered in the dashboard (never a fixed old domain).
        for key in ("WEB_APP_BASE_URL", "CORS_ALLOWED_ORIGINS", "GOOGLE_OAUTH_REDIRECT_URI",
                    "TRUSTED_HOSTS", "TASKPILOT_TOKEN_ISSUER"):
            self.assertEqual(self.env[key], {"sync": "false"}, key)
        self.assertNotIn("taskpilot.com", "\n".join(
            l for l in self.text.splitlines() if not l.lstrip().startswith("#")))


@unittest.skipUnless(VERCEL_JSON.is_file(), "frontend/vercel.json is outside this copy of the backend")
class VercelConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = json.loads(VERCEL_JSON.read_text(encoding="utf-8"))
        self.headers = {h["key"]: h["value"] for h in self.cfg["headers"][0]["headers"]}
        self.assertEqual(self.cfg["headers"][0]["source"], "/(.*)")

    def test_build_and_spa_fallback(self) -> None:
        self.assertEqual(self.cfg["framework"], "vite")
        self.assertEqual(self.cfg["buildCommand"], "npm run build")
        self.assertEqual(self.cfg["outputDirectory"], "dist")
        # /api/* is proxied to the API first (first-party cookies); everything else but the
        # built assets falls back to the SPA.
        self.assertEqual(self.cfg["rewrites"][0]["source"], "/api/:path*")
        dest = self.cfg["rewrites"][0]["destination"]
        self.assertTrue(dest.startswith("https://") and dest.endswith("/api/:path*"), dest)
        self.assertEqual(self.cfg["rewrites"][1:], [{"source": "/((?!assets/|api/).*)", "destination": "/index.html"}])
        deployment = json.loads((VERCEL_JSON.parent / "deployment.config.json").read_text(encoding="utf-8"))
        self.assertEqual(dest, deployment["apiOrigin"] + "/api/:path*")

    def test_security_headers(self) -> None:
        self.assertTrue(self.headers["Strict-Transport-Security"].startswith("max-age=63072000"))
        self.assertEqual(self.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.headers["X-Frame-Options"], "DENY")
        for key in ("Referrer-Policy", "Permissions-Policy", "Cross-Origin-Opener-Policy"):
            self.assertIn(key, self.headers)
        self.assertNotIn("Access-Control-Allow-Origin", self.headers)

    def test_csp(self) -> None:
        csp = dict(
            (d.split()[0], d.split()[1:]) for d in self.headers["Content-Security-Policy"].split(";") if d.strip()
        )
        self.assertEqual(csp["default-src"], ["'self'"])
        self.assertEqual(csp["script-src"], ["'self'"])
        api_origin = self.cfg["rewrites"][0]["destination"].removesuffix("/api/:path*")
        # Direct uploads are the only cross-origin connection; previews are same-origin.
        self.assertEqual(csp["connect-src"], ["'self'", api_origin])
        self.assertEqual(csp["img-src"], ["'self'", "data:", "blob:"])
        self.assertEqual(csp["frame-ancestors"], ["'none'"])
        self.assertEqual(csp["object-src"], ["'none'"])
        for directive, sources in csp.items():
            for source in sources:
                self.assertNotIn("*", source, directive)
                self.assertNotIn(source, ("'unsafe-inline'", "'unsafe-eval'", "http:", "https:"), directive)
                self.assertFalse(source.startswith("http://"), directive)


@unittest.skipUnless((BACKEND / "Dockerfile").is_file(), "the Dockerfile is not part of this copy of the backend")
class DockerfileStageTests(unittest.TestCase):
    def test_production_stage_is_the_default_build(self) -> None:
        text = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
        stages = re.findall(r"^FROM\s+\S+\s+AS\s+(\S+)", text, flags=re.M)
        self.assertEqual(stages[-1], "runtime")
        self.assertIn("db_migrations.py", text)
        self.assertIn("!db_migrations.py", (BACKEND / ".dockerignore").read_text(encoding="utf-8"))
        self.assertIn("--workers 1", text)


class MigrationModeTests(unittest.TestCase):
    def test_mode_parsing(self) -> None:
        with clean_env():
            self.assertEqual(db_migrations.migrations_mode(), "auto")
        with clean_env(TASKPILOT_DB_MIGRATIONS="External"):
            self.assertEqual(db_migrations.migrations_mode(), "external")
        with clean_env(TASKPILOT_DB_MIGRATIONS="sometimes"):
            with self.assertRaises(RuntimeError):
                db_migrations.migrations_mode()

    def test_versions_match_the_repositories(self) -> None:
        self.assertEqual(db_migrations.CLOUD_VERSION, cloud_repository.MIGRATION_VERSION)

    def test_external_mode_needs_postgres(self) -> None:
        with self.assertRaises(RuntimeError):
            db_migrations.require_applied(None, db_migrations.REQUIRED_VERSIONS)
        with clean_env(TASKPILOT_DB_MIGRATIONS="startup"):
            self.assertEqual(db_migrations.migrations_mode(), "startup")
            with self.assertRaises(RuntimeError):
                db_migrations.prepare_schema(None, db_migrations.REQUIRED_VERSIONS)
        with clean_env():
            self.assertFalse(db_migrations.prepare_schema(None, db_migrations.REQUIRED_VERSIONS))  # auto: caller migrates

    def test_pooled_endpoint_is_refused_for_migrations(self) -> None:
        pooled = "postgresql://tp:pw-123@ep-x-000000-pooler.ap-southeast-1.aws.neon.tech/db?sslmode=require"
        self.assertTrue(db_migrations.is_pooled_endpoint(pooled))
        self.assertFalse(db_migrations.is_pooled_endpoint(pooled.replace("-pooler", "")))
        with self.assertRaises(RuntimeError) as ctx:
            db_migrations.apply_all(pooled)
        self.assertNotIn("pw-123", str(ctx.exception))

    def test_cli_rejects_incomplete_configuration_without_leaking(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        bad = production_settings(database_url="postgresql://tp:Sup3rSecretPw@db.internal/x", csrf_secret="short")
        with patch("auth.config.load_auth_settings", return_value=bad), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(db_migrations.main([]), 2)
        self.assertIn("TASKPILOT_CSRF_SECRET", err.getvalue())
        self.assertNotIn("Sup3rSecretPw", out.getvalue() + err.getvalue())


class MigrationPostgresTests(unittest.TestCase):
    _pg_dir = None
    _port = None

    @classmethod
    def setUpClass(cls) -> None:
        initdb, pg_ctl = PG18_BIN / f"initdb{_EXE}", PG18_BIN / f"pg_ctl{_EXE}"
        if not initdb.is_file() or not pg_ctl.is_file():
            raise unittest.SkipTest("PostgreSQL binaries not installed")
        cls._pg_dir = tempfile.mkdtemp(prefix="tp_phase4_mig_")
        cls._port = _free_port()
        subprocess.run([str(initdb), "-D", cls._pg_dir, "-U", "postgres", "-A", "trust", "--encoding=UTF8"],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            subprocess.run([str(pg_ctl), "-D", cls._pg_dir, "-l", str(Path(cls._pg_dir) / "pg.log"),
                            "-o", f"-p {cls._port} -h 127.0.0.1" + _socket_opt(cls._pg_dir), "-w", "-t", "60", "start"],
                           check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=90)
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        pg_ctl = PG18_BIN / f"pg_ctl{_EXE}"
        if cls._pg_dir and pg_ctl.is_file():
            subprocess.run([str(pg_ctl), "-D", cls._pg_dir, "stop", "-m", "immediate"], check=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            shutil.rmtree(cls._pg_dir, ignore_errors=True)

    def fresh_db(self) -> str:
        name = f"tp_mig_{os.urandom(4).hex()}"
        with psycopg.connect(f"postgresql://postgres@127.0.0.1:{self._port}/postgres", autocommit=True,
                             connect_timeout=10) as conn:
            conn.execute(f"CREATE DATABASE {name}")
        dsn = f"postgresql://postgres@127.0.0.1:{self._port}/{name}"
        self.assertIn("127.0.0.1", dsn)
        return dsn

    def test_apply_once_and_idempotent(self) -> None:
        dsn = self.fresh_db()
        self.assertEqual(db_migrations.pending_versions(dsn), list(db_migrations.REQUIRED_VERSIONS))
        self.assertEqual(db_migrations.apply_all(dsn), list(db_migrations.REQUIRED_VERSIONS))
        self.assertEqual(db_migrations.apply_all(dsn), [])
        self.assertEqual(db_migrations.pending_versions(dsn), [])

    def test_overlapping_runs_apply_each_migration_once(self) -> None:
        dsn = self.fresh_db()
        results, errors = [], []

        def run() -> None:
            try:
                results.append(db_migrations.apply_all(dsn))
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(v for r in results for v in r), sorted(db_migrations.REQUIRED_VERSIONS))
        with psycopg.connect(dsn) as conn:
            rows = conn.execute("SELECT version, COUNT(*) FROM schema_migrations GROUP BY version").fetchall()
        self.assertEqual(sorted(rows), [(v, 1) for v in sorted(db_migrations.REQUIRED_VERSIONS)])

    def test_cli_check_apply_and_no_url_in_output(self) -> None:
        dsn = self.fresh_db()
        cfg = production_settings(database_url=dsn)

        def cli(*argv: str):
            out, err = io.StringIO(), io.StringIO()
            with patch("auth.config.load_auth_settings", return_value=cfg), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = db_migrations.main(list(argv))
            text = out.getvalue() + err.getvalue()
            self.assertNotIn(dsn, text)
            self.assertNotIn("127.0.0.1", text)
            return code, text

        code, text = cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("001_initial_auth, 002_cloud_jobs", text)
        self.assertEqual(db_migrations.pending_versions(dsn), list(db_migrations.REQUIRED_VERSIONS))  # unchanged
        self.assertEqual(cli()[0], 0)
        self.assertEqual(cli("--check"), (0, "migrations: pending: none\n"))

        unreachable = production_settings(database_url=f"postgresql://postgres:pw-xyz@127.0.0.1:{_free_port()}/none")
        out, err = io.StringIO(), io.StringIO()
        with patch("auth.config.load_auth_settings", return_value=unreachable), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(db_migrations.main([]), 1)
        self.assertNotIn("pw-xyz", out.getvalue() + err.getvalue())
        self.assertRegex(err.getvalue(), r"failed \(\w+\); nothing further was applied")

    def test_external_mode_service_checks_but_never_migrates(self) -> None:
        dsn = self.fresh_db()
        cfg = production_settings(database_url=dsn)
        with patch.dict(os.environ, {"TASKPILOT_DB_MIGRATIONS": "external"}):
            with self.assertRaises(RuntimeError) as ctx:
                build_auth_service(settings=cfg)
            self.assertIn("001_initial_auth", str(ctx.exception))
            self.assertNotIn(dsn, str(ctx.exception))
            self.assertEqual(db_migrations.applied_versions(dsn), [])  # nothing was created

            db_migrations.apply_all(dsn)
            svc = build_auth_service(settings=cfg)
            svc.repo.close()

    def test_startup_mode_migrates_once_under_the_lock_then_checks(self) -> None:
        dsn = self.fresh_db()
        cfg = production_settings(database_url=dsn)
        self.addCleanup(db_migrations._startup_done.clear)
        with patch.dict(os.environ, {"TASKPILOT_DB_MIGRATIONS": "startup"}):
            # Two processes starting at once (an old and a new instance during a deploy):
            # simulated by two threads with separate "process" state.
            errors = []

            def start() -> None:
                try:
                    db_migrations._startup_done.discard(dsn)
                    self.assertTrue(db_migrations.prepare_schema(dsn, db_migrations.REQUIRED_VERSIONS))
                except Exception as exc:  # pragma: no cover - reported below
                    errors.append(exc)

            threads = [threading.Thread(target=start) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(120)
            self.assertEqual(errors, [])
            with psycopg.connect(dsn) as conn:
                rows = conn.execute("SELECT version, COUNT(*) FROM schema_migrations GROUP BY version").fetchall()
            self.assertEqual(sorted(rows), [(v, 1) for v in sorted(db_migrations.REQUIRED_VERSIONS)])
            # The service then starts normally and never runs its own unlocked migration.
            with patch("auth.db.PostgresAuthRepository.apply_migrations", side_effect=AssertionError("unlocked")):
                svc = build_auth_service(settings=cfg)
            svc.repo.close()

    def test_auto_mode_unchanged(self) -> None:
        dsn = self.fresh_db()
        with clean_env():
            svc = build_auth_service(settings=production_settings(database_url=dsn))
        svc.repo.close()
        self.assertIn("001_initial_auth", db_migrations.applied_versions(dsn))


if __name__ == "__main__":
    unittest.main()
