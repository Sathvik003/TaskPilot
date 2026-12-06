"""
TaskPilot File Organizer - Batch 4 Pre-Downloads Safety Hardening Test Suite
----------------------------------------------------------------------------
Verifies:
1. Rejection of Windows User Profile Root (USERPROFILE / Path.home()) and Users directory.
2. Safe child folders (Downloads, Documents, Desktop, temp dirs) remain permitted.
3. In-progress download extensions (.crdownload, .part, .download, .downloading, .tmp) are excluded.
4. System files (desktop.ini, Thumbs.db) and Office lock files (~$*) are excluded.
5. Recent file modification safety buffer (60s) excludes active files.
6. Execution payload manipulation cannot bypass unsafe file or recent file exclusions.
7. Windows file-lock (WinError 32) retry mechanism succeeds on transient retry.
8. WinError 32 retry exhaustion produces a safe FAILED result.
9. Destination collisions are never retried.
10. TrustedHostMiddleware rejects arbitrary Host headers and permits localhost/127.0.0.1.
"""

import os
import sys
import time
import shutil
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.datastructures import parse_host_header

# Ensure backend root is on sys.path
backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from main import app
from organizer.scanner import validate_folder_path, scan_folder
from organizer.utils import (
    is_unsafe_or_system_file,
    is_file_modified_recently,
    safe_move_no_overwrite,
    DestinationCollisionError,
)
from organizer.planner import generate_organization_plan
from organizer.duplicates import find_duplicates
from organizer.execution import execute_organization_plan
from organizer.schemas import ApproveMoveItem, ExecuteRequest


def _backdate_file(file_path: str, seconds_ago: float = 120.0):
    """Utility to set a file's mtime and atime into the past."""
    past_time = time.time() - seconds_ago
    os.utime(file_path, (past_time, past_time))


class TestUserProfileAndSystemFolderProtection(unittest.TestCase):
    """Requirement 1: Protect the Windows User Profile Root and system directories."""

    def test_user_profile_root_is_rejected(self):
        home_path = str(Path.home())
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path(home_path)
        self.assertIn("user profile root", str(ctx.exception).lower())

    def test_users_directory_root_is_rejected(self):
        users_parent = str(Path.home().parent)
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path(users_parent)
        self.assertIn("users directory root", str(ctx.exception).lower())

    def test_safe_child_and_custom_folders_are_allowed(self):
        # A normal folder inside a temp directory must be allowed
        temp_dir = tempfile.mkdtemp(prefix="taskpilot_safe_child_")
        try:
            validated = validate_folder_path(temp_dir)
            self.assertEqual(str(validated), str(Path(temp_dir).resolve()))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_appdata_directories_are_rejected(self):
        appdata = os.environ.get("APPDATA")
        if appdata and os.path.exists(appdata):
            with self.assertRaises(ValueError) as ctx:
                validate_folder_path(appdata)
            self.assertTrue(
                "appdata" in str(ctx.exception).lower() or "system" in str(ctx.exception).lower()
            )

    def test_windows_old_is_rejected(self):
        temp_dir = tempfile.mkdtemp(prefix="taskpilot_")
        win_old = os.path.join(temp_dir, "Windows.old")
        os.makedirs(win_old, exist_ok=True)
        sub_folder = os.path.join(win_old, "Users")
        os.makedirs(sub_folder, exist_ok=True)
        try:
            with self.assertRaises(ValueError) as ctx:
                validate_folder_path(win_old)
            self.assertIn("windows.old", str(ctx.exception).lower())

            with self.assertRaises(ValueError) as ctx:
                validate_folder_path(sub_folder)
            self.assertIn("windows.old", str(ctx.exception).lower())
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


class TestUnsafeAndSystemFileExclusions(unittest.TestCase):
    """Requirement 2: Ignore Unsafe and System Files."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="taskpilot_unsafe_files_")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_is_unsafe_or_system_file_helper(self):
        # In-progress downloads
        self.assertTrue(is_unsafe_or_system_file("video.mp4.crdownload"))
        self.assertTrue(is_unsafe_or_system_file("installer.exe.part"))
        self.assertTrue(is_unsafe_or_system_file("archive.zip.download"))
        self.assertTrue(is_unsafe_or_system_file("data.bin.downloading"))
        self.assertTrue(is_unsafe_or_system_file("cache.tmp"))
        self.assertTrue(is_unsafe_or_system_file("C:\\Downloads\\file.crdownload"))

        # Windows shell metadata files
        self.assertTrue(is_unsafe_or_system_file("desktop.ini"))
        self.assertTrue(is_unsafe_or_system_file("DESKTOP.INI"))
        self.assertTrue(is_unsafe_or_system_file("Thumbs.db"))
        self.assertTrue(is_unsafe_or_system_file("thumbs.db"))

        # Office lock files
        self.assertTrue(is_unsafe_or_system_file("~$document.docx"))
        self.assertTrue(is_unsafe_or_system_file("~$budget.xlsx"))

        # Safe files
        self.assertFalse(is_unsafe_or_system_file("document.docx"))
        self.assertFalse(is_unsafe_or_system_file("photo.png"))
        self.assertFalse(is_unsafe_or_system_file("notes.txt"))

    def test_scanner_excludes_download_and_system_files(self):
        # Create unsafe files
        unsafe_names = [
            "download.iso.crdownload",
            "setup.exe.part",
            "file.download",
            "temp.downloading",
            "junk.tmp",
            "desktop.ini",
            "Thumbs.db",
            "~$report.docx",
        ]
        for name in unsafe_names:
            p = os.path.join(self.test_dir, name)
            with open(p, "w") as f:
                f.write("content")
            _backdate_file(p, seconds_ago=120)

        # Create one safe file
        safe_p = os.path.join(self.test_dir, "valid_document.pdf")
        with open(safe_p, "w") as f:
            f.write("safe pdf content")
        _backdate_file(safe_p, seconds_ago=120)

        res = scan_folder(self.test_dir, recent_buffer_seconds=60)
        scanned_names = [f.name for f in res.files]

        self.assertEqual(len(scanned_names), 1)
        self.assertIn("valid_document.pdf", scanned_names)
        for name in unsafe_names:
            self.assertNotIn(name, scanned_names)
        self.assertGreaterEqual(res.skipped_items, len(unsafe_names))

    def test_planner_and_duplicates_exclude_unsafe_files(self):
        from organizer.schemas import ScannedFile

        files = [
            ScannedFile(
                name="~$draft.docx",
                path=os.path.join(self.test_dir, "~$draft.docx"),
                extension=".docx",
                size_bytes=100,
                size_formatted="100 B",
                modified_date="2026-01-01T00:00:00Z",
                category="Word Documents",
            ),
            ScannedFile(
                name="desktop.ini",
                path=os.path.join(self.test_dir, "desktop.ini"),
                extension=".ini",
                size_bytes=200,
                size_formatted="200 B",
                modified_date="2026-01-01T00:00:00Z",
                category="Other",
            ),
            ScannedFile(
                name="real_doc.docx",
                path=os.path.join(self.test_dir, "real_doc.docx"),
                extension=".docx",
                size_bytes=500,
                size_formatted="500 B",
                modified_date="2026-01-01T00:00:00Z",
                category="Word Documents",
            ),
        ]

        plan = generate_organization_plan(files, self.test_dir)
        planned_names = [e.filename for e in plan.entries]
        self.assertEqual(planned_names, ["real_doc.docx"])

        dup_summary = find_duplicates(files, self.test_dir)
        self.assertEqual(len(dup_summary.groups), 0)

    def test_execution_payload_cannot_bypass_unsafe_file_exclusion(self):
        # Create an unsafe file directly on disk
        unsafe_file = os.path.join(self.test_dir, "malicious.crdownload")
        with open(unsafe_file, "w") as f:
            f.write("in-progress download")
        _backdate_file(unsafe_file, seconds_ago=120)

        db_path = os.path.join(self.test_dir, "test_organizer.db")

        # Crafted execution payload attempting to move the .crdownload file
        req = ExecuteRequest(
            folder_path=self.test_dir,
            approved_moves=[
                ApproveMoveItem(
                    original_path=unsafe_file,
                    category="Other",
                    expected_size_bytes=os.path.getsize(unsafe_file),
                )
            ],
            approved_quarantines=[],
        )

        res = execute_organization_plan(req, db_path=db_path)
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 1)
        self.assertIn("Safety violation", res.operations[0].message)
        # Ensure file was not moved
        self.assertTrue(os.path.exists(unsafe_file))


class TestRecentFileSafetyBuffer(unittest.TestCase):
    """Requirement 3: Recent File Safety Buffer."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="taskpilot_recent_buffer_")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_recent_file_buffer_helper(self):
        file_path = os.path.join(self.test_dir, "buffer_test.txt")
        with open(file_path, "w") as f:
            f.write("fresh")

        # Newly created file is within 60s
        self.assertTrue(is_file_modified_recently(file_path, buffer_seconds=60.0))

        # Backdated file (> 60s ago) is not recent
        _backdate_file(file_path, seconds_ago=100.0)
        self.assertFalse(is_file_modified_recently(file_path, buffer_seconds=60.0))

    def test_scanner_excludes_recently_modified_files(self):
        fresh_file = os.path.join(self.test_dir, "fresh_download.pdf")
        with open(fresh_file, "w") as f:
            f.write("fresh download")
        # Freshly created: mtime is current (within 60s)

        old_file = os.path.join(self.test_dir, "old_document.pdf")
        with open(old_file, "w") as f:
            f.write("old document")
        _backdate_file(old_file, seconds_ago=120.0)

        res = scan_folder(self.test_dir, recent_buffer_seconds=60.0)
        scanned_names = [f.name for f in res.files]

        self.assertIn("old_document.pdf", scanned_names)
        self.assertNotIn("fresh_download.pdf", scanned_names)
        self.assertGreaterEqual(res.skipped_items, 1)

    def test_execution_payload_cannot_bypass_recent_file_buffer(self):
        # Create a file that is fresh (modified right now)
        fresh_file = os.path.join(self.test_dir, "freshly_written.txt")
        with open(fresh_file, "w") as f:
            f.write("in-use data")

        db_path = os.path.join(self.test_dir, "test_organizer.db")

        req = ExecuteRequest(
            folder_path=self.test_dir,
            approved_moves=[
                ApproveMoveItem(
                    original_path=fresh_file,
                    category="Other",
                    expected_size_bytes=os.path.getsize(fresh_file),
                )
            ],
            approved_quarantines=[],
        )

        res = execute_organization_plan(req, db_path=db_path, recent_buffer_seconds=60.0)
        self.assertEqual(res.completed_count, 0)
        self.assertEqual(res.skipped_count, 1)
        self.assertIn("Safety notice", res.operations[0].message)
        self.assertIn("last 60 seconds", res.operations[0].message)
        self.assertTrue(os.path.exists(fresh_file))


class TestWindowsFileLockRetry(unittest.TestCase):
    """Requirement 4: Windows File-Lock Retry."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="taskpilot_file_lock_")
        self.src = os.path.join(self.test_dir, "source.txt")
        with open(self.src, "w") as f:
            f.write("data to move")
        self.dst = os.path.join(self.test_dir, "sub", "source.txt")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @patch("organizer.utils.time.sleep", return_value=None)
    def test_winerror_32_retry_success_after_transient_lock(self, mock_sleep):
        """Simulate WinError 32 on the first two attempts, succeeding on attempt 3."""
        attempts = 0

        def flaky_rename(s, d):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                err = PermissionError("The process cannot access the file because it is being used by another process.")
                err.winerror = 32
                raise err
            # Third attempt succeeds by creating destination and unlinking source
            shutil.copy2(s, d)
            os.remove(s)

        with patch("organizer.utils.os.name", "nt"), patch("organizer.utils.os.rename", side_effect=flaky_rename):
            safe_move_no_overwrite(self.src, self.dst)

        self.assertEqual(attempts, 3)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertTrue(os.path.exists(self.dst))
        self.assertFalse(os.path.exists(self.src))

    @patch("organizer.utils.time.sleep", return_value=None)
    def test_winerror_32_retry_exhaustion_raises(self, mock_sleep):
        """Simulate WinError 32 on all attempts; verify retry exhaustion raises PermissionError."""
        def persistent_lock(s, d):
            err = PermissionError("Locked by antivirus")
            err.winerror = 32
            raise err

        with patch("organizer.utils.os.name", "nt"), patch("organizer.utils.os.rename", side_effect=persistent_lock):
            with self.assertRaises(PermissionError) as ctx:
                safe_move_no_overwrite(self.src, self.dst)
            self.assertEqual(getattr(ctx.exception, "winerror", None), 32)

        # 1 initial attempt + 3 retries = 4 total calls, 3 sleeps
        self.assertEqual(mock_sleep.call_count, 3)

    @patch("organizer.utils.time.sleep", return_value=None)
    def test_destination_collision_is_not_retried(self, mock_sleep):
        """Destination collisions (WinError 183 / FileExistsError) must fail immediately without retry."""
        # Create collision at destination
        os.makedirs(os.path.dirname(self.dst), exist_ok=True)
        with open(self.dst, "w") as f:
            f.write("already here")

        with self.assertRaises(DestinationCollisionError):
            safe_move_no_overwrite(self.src, self.dst)

        # No sleep calls, failed immediately
        self.assertEqual(mock_sleep.call_count, 0)

    @patch("organizer.utils.time.sleep", return_value=None)
    def test_unrelated_os_error_is_not_retried(self, mock_sleep):
        """Unrelated filesystem errors (e.g. WinError 5 Access Denied) must not be retried."""
        def access_denied(s, d):
            err = PermissionError("Access is denied")
            err.winerror = 5
            raise err

        with patch("organizer.utils.os.name", "nt"), patch("organizer.utils.os.rename", side_effect=access_denied):
            with self.assertRaises(PermissionError):
                safe_move_no_overwrite(self.src, self.dst)

        self.assertEqual(mock_sleep.call_count, 0)


class TestHostHeaderProtection(unittest.TestCase):
    """Requirement 5: Host Header Protection with TrustedHostMiddleware."""

    def test_trusted_host_middleware_installed_and_configured(self):
        th_middlewares = [
            m for m in app.user_middleware
            if "TrustedHostMiddleware" in str(m.cls)
        ]
        self.assertTrue(len(th_middlewares) > 0, "TrustedHostMiddleware must be installed on FastAPI app.")
        kwargs = th_middlewares[0].kwargs
        allowed_hosts = kwargs.get("allowed_hosts", [])

        # Allowed local development hostnames
        self.assertIn("localhost", allowed_hosts)
        self.assertIn("127.0.0.1", allowed_hosts)

        # No wildcard or arbitrary external hosts permitted
        self.assertNotIn("*", allowed_hosts)
        self.assertNotIn("evil.com", allowed_hosts)
        self.assertNotIn("attacker.local", allowed_hosts)

    def test_host_header_matching_logic(self):
        th_middlewares = [
            m for m in app.user_middleware
            if "TrustedHostMiddleware" in str(m.cls)
        ]
        allowed_hosts = th_middlewares[0].kwargs.get("allowed_hosts", [])
        middleware = TrustedHostMiddleware(app=None, allowed_hosts=allowed_hosts)

        def is_host_allowed(host_header: str) -> bool:
            parsed = parse_host_header(host_header)
            if not parsed:
                return False
            h = parsed.host.lower()
            return h in middleware.allowed_hosts

        # Valid local hosts
        self.assertTrue(is_host_allowed("localhost"))
        self.assertTrue(is_host_allowed("localhost:8000"))
        self.assertTrue(is_host_allowed("127.0.0.1"))
        self.assertTrue(is_host_allowed("127.0.0.1:8000"))
        self.assertTrue(is_host_allowed("[::1]:8000"))
        self.assertTrue(is_host_allowed("testserver"))

        # Blocked external / attacker hosts
        self.assertFalse(is_host_allowed("evil.com"))
        self.assertFalse(is_host_allowed("evil.com:8000"))
        self.assertFalse(is_host_allowed("attacker.local:8000"))
        self.assertFalse(is_host_allowed("rebind.attacker.site"))


if __name__ == "__main__":
    unittest.main()
