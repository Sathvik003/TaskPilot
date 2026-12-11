"""
Phase 1D-2 cross-language contract test: the real FastAPI auth backend (served on
127.0.0.1 with an in-memory SQLite auth database, a fake Google verifier and mock email)
driven by the real Electron main-process auth modules (Node).

Checks the full desktop flow end to end: client state, loopback redirect, PKCE exchange,
Google onboarding + consent, JWKS lease verification in Node, refresh rotation, replay
detection, bearer API calls and logout revocation.

Safety: nothing leaves 127.0.0.1 (the fake Google URL is parsed, never fetched); email
and SMTP are blocked; no real accounts, files or databases are touched.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from datetime import timezone
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
BACKEND = REPO / "backend"
DRIVER = HERE.parent / "__tests__" / "fixtures" / "contractDriver.cjs"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(shutil.which("node") is None, "Node.js is required for the contract test")
class DesktopAuthContractTest(unittest.TestCase):
    def test_electron_auth_modules_against_the_real_backend(self) -> None:
        import requests
        import uvicorn

        import main  # noqa: F401  (backend app)
        from auth.crypto import EdDSAKeyManager
        from auth.db import SQLiteAuthRepository
        from auth.dependencies import set_auth_service_for_testing
        from auth.email_service import MockEmailProvider
        from auth.google_oidc import VerifiedGoogleClaims
        from auth.service import AuthService
        from test_auth_phase1b import _FakeGoogleVerifier, _make_settings

        blocked: list = []

        def _no_post(url, **kwargs):
            blocked.append(url)
            raise requests.ConnectionError("blocked in tests")

        def _no_smtp(host, *a, **k):
            blocked.append(host)
            raise ConnectionRefusedError("blocked in tests")

        repo = SQLiteAuthRepository(":memory:")
        repo.apply_migrations()
        settings = _make_settings()
        svc = AuthService(
            settings=settings,
            repo=repo,
            email_provider=MockEmailProvider(),
            key_manager=EdDSAKeyManager(settings),
            google_verifier=_FakeGoogleVerifier(
                VerifiedGoogleClaims(
                    sub="google-contract-sub",
                    email="contract@example.test",
                    email_normalized="contract@example.test",
                    email_verified=True,
                    full_name="Contract User",
                    avatar_url=None,
                )
            ),
        )
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
        with patch("auth.email_service.requests.post", side_effect=_no_post), patch(
            "auth.email_service.smtplib.SMTP", side_effect=_no_smtp
        ):
            set_auth_service_for_testing(svc)
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            try:
                deadline = time.time() + 20
                while not server.started and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(server.started, "backend did not start")
                env = {k: v for k, v in os.environ.items() if not k.startswith("TASKPILOT_")}
                env["TP_CONTRACT_BASE"] = f"http://127.0.0.1:{port}"
                proc = subprocess.run(
                    ["node", str(DRIVER)],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            finally:
                server.should_exit = True
                thread.join(timeout=15)
                set_auth_service_for_testing(None)
                repo.close()

        self.assertEqual(blocked, [])
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
        self.assertTrue(lines, f"driver produced no result (exit {proc.returncode}): {proc.stderr[-800:]}")
        r = json.loads(lines[-1])
        self.assertNotIn("fatal", r, r.get("fatal"))
        self.assertEqual(proc.returncode, 0)

        self.assertEqual(r["initial"], "signed_out")
        self.assertEqual(r["startParams"], ["code_challenge", "platform", "redirect_uri", "state"])
        self.assertTrue(r["serverStateDiffers"])
        self.assertEqual(r["loopbackHost"], "127.0.0.1:PORT")
        self.assertTrue(r["loopbackStateIsClientState"])
        self.assertEqual(r["loopbackStatus"], 200)
        self.assertTrue(r["onboarding"])
        self.assertEqual(r["afterSignup"], {"state": "authenticated", "mode": "online", "hasUser": True, "welcome": True})
        self.assertTrue(r["leaseVerifiedWithServerJwks"])
        self.assertTrue(r["refreshFormat"])
        self.assertTrue(r["offlineGraceWithServerLease"])
        self.assertTrue(r["statusHasNoSecrets"])
        self.assertTrue(r["sessionsListed"])
        self.assertTrue(r["rotated"])
        self.assertEqual(r["replayStatus"], 401)
        self.assertEqual(r["afterReplay"], {"state": "signed_out", "stored": False})
        self.assertEqual(r["existingUser"], "authenticated")
        self.assertEqual(r["logout"], {"revokedRemotely": True, "state": "signed_out", "stored": False})
        self.assertEqual(r["refreshAfterLogout"], 401)


if __name__ == "__main__":
    unittest.main()
