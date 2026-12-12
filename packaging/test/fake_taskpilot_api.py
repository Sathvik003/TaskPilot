"""
Fake TaskPilot cloud API for the packaged-app end-to-end test (Phase 4 Step 6).

Runs the REAL backend auth service in cloud mode on 127.0.0.1 only, with synthetic,
throwaway settings, so the installed TEST build can sign in, refresh, get an offline lease
and call the remote Code Optimizer without ever contacting the production API:

  - signing key: a fresh Ed25519 key generated in memory for this run (never written to
    disk, never the development signing key); published at /api/auth/jwks;
  - databases: SQLite files below the given temporary folder;
  - email: the in-memory mock provider (TASKPILOT_ENV=test); nothing is sent or logged;
  - /api/optimize: a deterministic stub (no AI provider, no key);
  - no .env is read (PYTHON_DOTENV_DISABLED).

Test-only helper routes (this harness only, never part of the product):
  GET /__e2e__/otp     latest mock OTP (read by the test driver over loopback; never printed)
  GET /__e2e__/stats   request counters (jwks, optimize, refresh)

Usage: backend/venv/Scripts/python.exe -I packaging/test/fake_taskpilot_api.py <tmpdir> <port>
"""
import os
import secrets
import sys
from pathlib import Path


def main() -> int:
    tmp = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    repo = Path(__file__).resolve().parents[2]
    backend = repo / "backend"
    tmp.mkdir(parents=True, exist_ok=True)

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")

    for name in [k for k in os.environ if k.startswith(("TASKPILOT_", "GOOGLE_", "RESEND_", "GMAIL_"))]:
        del os.environ[name]
    origin = f"http://127.0.0.1:{port}"
    os.environ.update(
        {
            "PYTHON_DOTENV_DISABLED": "1",
            "TASKPILOT_ENV": "test",
            "TASKPILOT_RUNTIME_MODE": "cloud",
            "TASKPILOT_EMAIL_MODE": "mock",
            "TASKPILOT_AUTH_SQLITE_PATH": str(tmp / "fake_api_auth.sqlite3"),
            "TASKPILOT_CLOUD_SQLITE_PATH": str(tmp / "fake_api_cloud.sqlite3"),
            "TASKPILOT_CLOUD_STORAGE_DIR": str(tmp / "fake_api_storage"),
            "TASKPILOT_JWT_PRIVATE_KEY_PEM": pem,
            "TASKPILOT_JWT_KEY_ID": "tp-e2e-" + secrets.token_hex(4),
            "TASKPILOT_OTP_PEPPER": secrets.token_urlsafe(32),
            "TASKPILOT_CSRF_SECRET": secrets.token_urlsafe(32),
            "TASKPILOT_OAUTH_STATE_SECRET": secrets.token_urlsafe(32),
            "CORS_ALLOWED_ORIGINS": origin,
            "WEB_APP_BASE_URL": origin,
            "TRUSTED_HOSTS": "127.0.0.1",
            "LOCALAPPDATA": str(tmp / "fake_api_localappdata"),
            "GEMINI_API_KEY": "",
        }
    )
    sys.path.insert(0, str(backend))

    import uvicorn
    from fastapi import Request

    import main as backend_main
    from auth.dependencies import get_auth_service

    stats = {"jwks": 0, "optimize": 0, "refresh": 0, "otp_verify": 0}

    def fake_optimizer(code: str, language: str, context: str):
        return {
            "optimized_code": code.strip() + "\n",
            "changes": ["e2e stub: trimmed whitespace"],
            "warnings": [],
            "summary": "e2e stub optimizer",
        }

    backend_main.run_optimizer = fake_optimizer
    app = backend_main.build_app(backend_main.load_auth_settings())

    @app.middleware("http")
    async def count(request: Request, call_next):
        path = request.url.path
        if path == "/api/auth/jwks":
            stats["jwks"] += 1
        elif path == "/api/optimize":
            stats["optimize"] += 1
        elif path == "/api/auth/desktop/refresh":
            stats["refresh"] += 1
        elif path == "/api/auth/desktop/otp/verify":
            stats["otp_verify"] += 1
        return await call_next(request)

    @app.get("/__e2e__/otp")
    def latest_otp():
        msgs = [m for m in get_auth_service().email_provider.sent_messages if m.kind == "otp"]
        return {"otp": msgs[-1].otp_code if msgs else None}

    @app.get("/__e2e__/stats")
    def get_stats():
        return dict(stats)

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
