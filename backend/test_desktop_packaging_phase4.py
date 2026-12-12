"""
Phase 4 Step 6: the packaged (PyInstaller, sys.frozen) desktop backend.

- verify-only is mandatory when frozen, whatever the environment says;
- a frozen backend never builds the cloud app;
- no .env is read when frozen (auth config and optimizer service);
- the conversion database location can be moved (the installed app keeps it in
  %LOCALAPPDATA%\\TaskPilot\\data), and ownership checks follow it.

Synthetic temporary folders only; no network, no real databases.
"""

import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

from auth import desktop_verify  # noqa: E402


class FrozenModeTests(unittest.TestCase):
    def test_verify_only_is_forced_when_frozen(self):
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.dict(
            os.environ, {desktop_verify.MODE_ENV: "local"}
        ):
            self.assertTrue(desktop_verify.packaged_build())
            self.assertEqual(desktop_verify.desktop_auth_mode(), desktop_verify.MODE_VERIFY_ONLY)
            self.assertTrue(desktop_verify.verify_only_enabled())

    def test_not_frozen_keeps_the_environment_setting(self):
        with mock.patch.dict(os.environ, {desktop_verify.MODE_ENV: "local"}):
            if hasattr(sys, "frozen"):
                self.skipTest("running frozen")
            self.assertFalse(desktop_verify.packaged_build())
            self.assertEqual(desktop_verify.desktop_auth_mode(), "local")

    def test_frozen_backend_refuses_the_cloud_app(self):
        import main

        with mock.patch.object(desktop_verify, "packaged_build", return_value=True):
            for mode in ("cloud", "something-else"):
                with self.assertRaises(RuntimeError):
                    main.build_app(types.SimpleNamespace(runtime_mode=mode))


class NoDotenvWhenFrozenTests(unittest.TestCase):
    PROBE = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "frozen = sys.argv[2] == '1'\n"
        "if frozen:\n"
        "    sys.frozen = True\n"
        "import dotenv\n"
        "calls = []\n"
        "dotenv.load_dotenv = lambda *a, **k: calls.append(str(k.get('dotenv_path') or a[:1]))\n"
        "import auth.config\n"
        "import optimizer_service\n"
        "print(len(calls))\n"
    )

    def _dotenv_calls(self, frozen):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "TASKPILOT_"))}
        out = subprocess.run(
            [sys.executable, "-I", "-c", self.PROBE, str(BACKEND), "1" if frozen else "0"],
            capture_output=True, text=True, env=env, timeout=120, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        return int(out.stdout.strip().splitlines()[-1])

    def test_frozen_backend_never_reads_dotenv(self):
        self.assertEqual(self._dotenv_calls(frozen=True), 0)

    def test_development_still_reads_dotenv(self):
        self.assertEqual(self._dotenv_calls(frozen=False), 2)


class ConversionDbLocationTests(unittest.TestCase):
    def test_conversion_db_follows_the_environment(self):
        from conversion import conversion_service
        from local_data import ownership

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "data", "taskpilot_conversions.db")
            with mock.patch.dict(os.environ, {"TASKPILOT_CONVERSION_DB_PATH": target}):
                conn = conversion_service._get_conv_db()
                conn.close()
                self.assertTrue(os.path.isfile(target))
                self.assertEqual(ownership._conversion_path(None), os.path.abspath(target))
                # an explicit path still wins
                explicit = os.path.join(tmp, "explicit.db")
                self.assertEqual(ownership._conversion_path(explicit), os.path.abspath(explicit))

    def test_default_location_unchanged_without_the_variable(self):
        from conversion import conversion_service
        from local_data import ownership

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TASKPILOT_CONVERSION_DB_PATH", None)
            self.assertEqual(
                ownership._conversion_path(None), os.path.abspath(conversion_service.DEFAULT_CONVERSION_DB_PATH)
            )


if __name__ == "__main__":
    unittest.main()
