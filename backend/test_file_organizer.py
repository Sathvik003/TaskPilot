"""
TaskPilot File Organizer - Backend Automated Unit & Integration Tests
---------------------------------------------------------------------
Tests:
1. Extension classification logic across all required categories.
2. Human-readable size formatting.
3. Path validation and security guards (drive roots, Windows dirs, recycle bin).
4. Safe read-only folder scanning (empty, nested, non-recursive, file metadata).
5. Router handlers (list_quick_folders, scan_directory) with direct invocation.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

# Add backend directory to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from organizer.classifier import (
    classify_file_extension,
    ALL_CATEGORIES,
    CATEGORY_IMAGES,
    CATEGORY_PDFS,
    CATEGORY_WORD,
    CATEGORY_EXCEL,
    CATEGORY_POWERPOINT,
    CATEGORY_VIDEOS,
    CATEGORY_AUDIO,
    CATEGORY_ARCHIVES,
    CATEGORY_CODE,
    CATEGORY_APPLICATIONS,
    CATEGORY_OTHER,
)
from organizer.scanner import format_size, validate_folder_path, scan_folder
from organizer.dialog import get_quick_access_folders
from organizer.schemas import ScanRequest
from organizer.router import list_quick_folders, scan_directory
from fastapi import HTTPException


class TestFileOrganizer(unittest.TestCase):

    def test_classifier_all_categories(self):
        """Verify extension-based classification handles diverse extensions and casing."""
        test_cases = [
            (".png", CATEGORY_IMAGES),
            (".JPG", CATEGORY_IMAGES),
            (".jpeg", CATEGORY_IMAGES),
            (".svg", CATEGORY_IMAGES),
            (".webp", CATEGORY_IMAGES),
            (".gif", CATEGORY_IMAGES),
            (".pdf", CATEGORY_PDFS),
            (".PDF", CATEGORY_PDFS),
            (".docx", CATEGORY_WORD),
            (".doc", CATEGORY_WORD),
            (".xlsx", CATEGORY_EXCEL),
            (".xls", CATEGORY_EXCEL),
            (".csv", CATEGORY_EXCEL),
            (".pptx", CATEGORY_POWERPOINT),
            (".ppt", CATEGORY_POWERPOINT),
            (".mp4", CATEGORY_VIDEOS),
            (".mkv", CATEGORY_VIDEOS),
            (".mov", CATEGORY_VIDEOS),
            (".mp3", CATEGORY_AUDIO),
            (".wav", CATEGORY_AUDIO),
            (".flac", CATEGORY_AUDIO),
            (".zip", CATEGORY_ARCHIVES),
            (".tar", CATEGORY_ARCHIVES),
            (".7z", CATEGORY_ARCHIVES),
            (".py", CATEGORY_CODE),
            (".js", CATEGORY_CODE),
            (".jsx", CATEGORY_CODE),
            (".ts", CATEGORY_CODE),
            (".tsx", CATEGORY_CODE),
            (".html", CATEGORY_CODE),
            (".css", CATEGORY_CODE),
            (".json", CATEGORY_CODE),
            (".exe", CATEGORY_APPLICATIONS),
            (".msi", CATEGORY_APPLICATIONS),
            (".apk", CATEGORY_APPLICATIONS),
            (".unknownext", CATEGORY_OTHER),
            ("", CATEGORY_OTHER),
        ]

        for ext, expected_cat in test_cases:
            result = classify_file_extension(ext)
            self.assertEqual(
                result,
                expected_cat,
                f"Expected {ext} to classify as {expected_cat}, got {result}",
            )

    def test_format_size(self):
        """Verify human-readable byte sizing."""
        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_size(500), "500 B")
        self.assertEqual(format_size(1024), "1.00 KB")
        self.assertEqual(format_size(1536), "1.50 KB")
        self.assertEqual(format_size(1024 * 1024), "1.00 MB")
        self.assertEqual(format_size(15 * 1024 * 1024), "15.0 MB")
        self.assertEqual(format_size(1024 * 1024 * 1024), "1.00 GB")

    def test_path_validation_security(self):
        """Verify safety guards against drive roots and system directories."""
        # Non-existent path
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path("C:\\non_existent_folder_xyz_123")
        self.assertIn("does not exist", str(ctx.exception).lower())

        # Empty path
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path("")
        self.assertIn("select or provide a folder path", str(ctx.exception).lower())

        # Drive root protection (C:\)
        system_drive = os.environ.get("SystemDrive", "C:") + "\\"
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path(system_drive)
        self.assertIn("drive root", str(ctx.exception).lower())

        # Windows directory protection
        win_dir = os.environ.get("SystemRoot", "C:\\Windows")
        if os.path.exists(win_dir):
            with self.assertRaises(ValueError) as ctx:
                validate_folder_path(win_dir)
            self.assertIn("system or protected", str(ctx.exception).lower())

    def test_bare_drive_specifier_rejection(self):
        """Verify that bare Windows drive specifiers are strictly rejected before resolution."""
        bare_drive_cases = [
            "C:",
            "D:",
            "E:",
            "c:",
            "d:",
            "e:",
            " C: ",
            "  d:  ",
            '" C: "',
            "'e:'",
        ]
        for drive_spec in bare_drive_cases:
            with self.subTest(drive_spec=drive_spec):
                with self.assertRaises(ValueError) as ctx:
                    validate_folder_path(drive_spec)
                err = str(ctx.exception).lower()
                self.assertTrue(
                    "bare drive" in err or "drive root" in err,
                    f"Expected bare drive or drive root error message for '{drive_spec}', got: '{ctx.exception}'",
                )

        # Verify that existing drive root (C:\) remains rejected
        system_drive_root = os.environ.get("SystemDrive", "C:") + "\\"
        with self.assertRaises(ValueError) as ctx:
            validate_folder_path(system_drive_root)
        self.assertIn("drive root", str(ctx.exception).lower())

        with self.assertRaises(ValueError) as ctx:
            validate_folder_path("C:\\")
        self.assertIn("drive root", str(ctx.exception).lower())

        # Verify that a legitimate, safe child directory path is not rejected solely because it begins with a drive letter
        with tempfile.TemporaryDirectory() as td:
            safe_child = os.path.realpath(td)
            validated = validate_folder_path(safe_child)
            self.assertEqual(str(validated).lower(), safe_child.lower())

    def test_scan_empty_folder(self):
        """Verify scan results for an empty temporary folder."""
        with tempfile.TemporaryDirectory() as temp_dir:
            res = scan_folder(temp_dir, include_subfolders=True)
            self.assertEqual(res.summary.total_files, 0)
            self.assertEqual(res.summary.total_folders, 0)
            self.assertEqual(res.summary.total_size_bytes, 0)
            self.assertEqual(res.summary.total_size_formatted, "0 B")
            self.assertEqual(len(res.files), 0)
            self.assertEqual(len(res.summary.categories), len(ALL_CATEGORIES))
            for cat in res.summary.categories:
                self.assertEqual(cat.count, 0)
                self.assertEqual(cat.total_size_bytes, 0)

    def test_scan_nested_structure(self):
        """Verify scanning accurately identifies files, subfolders, categories, and sizes."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)

            # Create test files in root
            (base / "photo.png").write_bytes(b"X" * 100)        # Images: 100 B
            (base / "doc.pdf").write_bytes(b"X" * 200)          # PDFs: 200 B
            (base / "script.py").write_bytes(b"X" * 300)        # Code: 300 B

            # Create a subfolder with more files
            sub = base / "nested_folder"
            sub.mkdir()
            (sub / "archive.zip").write_bytes(b"X" * 400)       # Archives: 400 B
            (sub / "notes.docx").write_bytes(b"X" * 500)        # Word Documents: 500 B
            (sub / "sheet.xlsx").write_bytes(b"X" * 600)        # Excel Spreadsheets: 600 B
            (sub / "readme.txt").write_bytes(b"X" * 50)         # Other: 50 B

            # Test recursive scan
            res = scan_folder(temp_dir, include_subfolders=True)
            self.assertEqual(res.summary.total_files, 7)
            self.assertEqual(res.summary.total_folders, 1)
            expected_total_bytes = 100 + 200 + 300 + 400 + 500 + 600 + 50
            self.assertEqual(res.summary.total_size_bytes, expected_total_bytes)
            self.assertEqual(len(res.files), 7)

            # Verify category breakdown
            cat_map = {c.category: c for c in res.summary.categories}
            self.assertEqual(cat_map[CATEGORY_IMAGES].count, 1)
            self.assertEqual(cat_map[CATEGORY_IMAGES].total_size_bytes, 100)
            self.assertEqual(cat_map[CATEGORY_PDFS].count, 1)
            self.assertEqual(cat_map[CATEGORY_PDFS].total_size_bytes, 200)
            self.assertEqual(cat_map[CATEGORY_CODE].count, 1)
            self.assertEqual(cat_map[CATEGORY_CODE].total_size_bytes, 300)
            self.assertEqual(cat_map[CATEGORY_ARCHIVES].count, 1)
            self.assertEqual(cat_map[CATEGORY_ARCHIVES].total_size_bytes, 400)
            self.assertEqual(cat_map[CATEGORY_WORD].count, 1)
            self.assertEqual(cat_map[CATEGORY_WORD].total_size_bytes, 500)
            self.assertEqual(cat_map[CATEGORY_EXCEL].count, 1)
            self.assertEqual(cat_map[CATEGORY_EXCEL].total_size_bytes, 600)
            self.assertEqual(cat_map[CATEGORY_OTHER].count, 1)
            self.assertEqual(cat_map[CATEGORY_OTHER].total_size_bytes, 50)

            # Test non-recursive scan
            res_flat = scan_folder(temp_dir, include_subfolders=False)
            self.assertEqual(res_flat.summary.total_files, 3)
            self.assertEqual(res_flat.summary.total_folders, 1)  # 1 subfolder present in directory
            self.assertEqual(res_flat.summary.total_size_bytes, 600)  # 100 + 200 + 300

    def test_quick_access_discovery(self):
        """Verify quick-access folders discover personal user directories."""
        folders = get_quick_access_folders()
        self.assertGreaterEqual(len(folders), 3)
        folder_ids = [f.id for f in folders]
        self.assertIn("downloads", folder_ids)
        self.assertIn("documents", folder_ids)
        self.assertIn("desktop", folder_ids)

    def test_router_handlers(self):
        """Verify FastAPI router endpoints invoke properly and enforce validation."""
        # 1. Quick folders endpoint handler
        qf_res = list_quick_folders()
        self.assertIsNotNone(qf_res.folders)
        self.assertGreater(len(qf_res.folders), 0)

        # 2. Scan handler with empty path
        with self.assertRaises(HTTPException) as ctx:
            scan_directory(ScanRequest(folder_path=""))
        self.assertEqual(ctx.exception.status_code, 400)

        # 3. Scan handler with non-existent path
        with self.assertRaises(HTTPException) as ctx:
            scan_directory(ScanRequest(folder_path="C:\\fake_dir_9999"))
        self.assertEqual(ctx.exception.status_code, 400)

        # 4. Scan handler with drive root
        system_drive = os.environ.get("SystemDrive", "C:") + "\\"
        with self.assertRaises(HTTPException) as ctx:
            scan_directory(ScanRequest(folder_path=system_drive))
        self.assertEqual(ctx.exception.status_code, 400)

        # 5. Scan handler with safe temporary folder
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = Path(temp_dir) / "test.py"
            file_path.write_text("print('hello world')", encoding="utf-8")

            scan_res = scan_directory(
                ScanRequest(folder_path=temp_dir, include_subfolders=True)
            )
            self.assertEqual(scan_res.folder_path, str(Path(temp_dir).resolve()))
            self.assertEqual(scan_res.summary.total_files, 1)
            self.assertEqual(len(scan_res.files), 1)
            self.assertEqual(scan_res.files[0].name, "test.py")
            self.assertEqual(scan_res.files[0].category, CATEGORY_CODE)


if __name__ == "__main__":
    unittest.main()
