"""
Phase 4: desktop reliability and cross-platform safety. Temporary folders only; nothing is
scanned, moved or deleted.

- The desktop app (main.app in desktop mode) serves the local organizer and converter
  routes and none of the cloud service's /api/cloud routes.
- macOS/Linux folder protection helpers: system folders, ~/Library and hidden settings
  folders in the home folder (~/.ssh, ~/.config) are refused; ordinary folders and
  external drives are not. (The os.name gate itself only runs on macOS/Linux.)
- Windows validation is unchanged.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from organizer import scanner


class DesktopRouteSetTests(unittest.TestCase):
    def test_desktop_app_has_local_routes_and_no_cloud_routes(self):
        import main

        def walk(routes, prefix=""):
            # Recent FastAPI keeps each included router as one entry holding the original router.
            for r in routes:
                if getattr(r, "path", None):
                    yield prefix + r.path
                inner = getattr(r, "original_router", None)
                if inner is not None:
                    yield from walk(inner.routes, prefix + (getattr(r.include_context, "prefix", "") or ""))

        paths = set(walk(main.app.routes))
        self.assertFalse([p for p in paths if p == "/api/cloud" or p.startswith("/api/cloud/")])
        for expected in ("/health", "/organizer/select-folder", "/conversion/select-destination"):
            self.assertIn(expected, paths)


class PosixHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve() / "home-u"
        for d in (".ssh", ".config/app", "Documents/reports", "Library/Preferences"):
            (self.home / d).mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_hidden_home_folders_are_detected(self):
        h = self.home
        self.assertTrue(scanner.is_posix_hidden_home_dir(h / ".ssh", home=h))
        self.assertTrue(scanner.is_posix_hidden_home_dir(h / ".config" / "app", home=h))
        self.assertFalse(scanner.is_posix_hidden_home_dir(h / "Documents" / "reports", home=h))
        self.assertFalse(scanner.is_posix_hidden_home_dir(h, home=h))
        self.assertFalse(scanner.is_posix_hidden_home_dir(Path(self.tmp.name) / ".elsewhere", home=h))

    def test_forbidden_set_covers_system_and_library_folders_only(self):
        forbidden = scanner.get_posix_forbidden_paths(home=self.home)
        for p in ("/etc", "/usr", "/var", "/system", "/library", "/applications", "/private", "/opt", "/root", "/tmp"):
            self.assertIn(p, forbidden)
        self.assertIn(str(self.home / "Library").lower(), forbidden)
        for allowed in ("/volumes", "/media", "/mnt", "/home", "/users", str(self.home / "Documents").lower()):
            self.assertNotIn(allowed, forbidden)

    def test_windows_does_not_use_the_posix_list(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        self.assertNotIn("/etc", scanner.get_forbidden_system_paths())


@unittest.skipUnless(os.name == "nt", "Windows behaviour")
class WindowsUnchangedTests(unittest.TestCase):
    def test_system_folders_and_home_are_refused(self):
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        with self.assertRaises(ValueError):
            scanner.validate_folder_path(windir)
        with self.assertRaises(ValueError):
            scanner.validate_folder_path(str(Path.home()))
        with self.assertRaises(ValueError):
            scanner.validate_folder_path("C:\\")

    def test_a_synthetic_temporary_folder_is_allowed(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "synthetic"
            target.mkdir()
            self.assertEqual(scanner.validate_folder_path(str(target)), target.resolve())


if __name__ == "__main__":
    unittest.main()
