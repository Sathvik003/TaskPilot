"""
TaskPilot File Organizer - Zero-Byte Duplicate Exclusion Test Suite
-------------------------------------------------------------------
Tests:
1. Multiple zero-byte files with different names/extensions are excluded from duplicate detection.
2. Two non-empty files with identical contents are properly detected as duplicates.
3. Two non-empty files with different contents (same size and different size) are NOT duplicates.
4. Mixed empty and non-empty files correctly detect non-empty duplicates while excluding empty files.
5. Empty files are never recommended or selected for duplicate quarantine.
"""

import os
import sys
import tempfile
import hashlib
import unittest

# Ensure backend root is on sys.path
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from pathlib import Path
from organizer.scanner import scan_folder


class TestZeroByteDuplicateExclusion(unittest.TestCase):
    """
    Validates that zero-byte files are excluded from duplicate detection by default
    while preserving accurate duplicate detection among non-empty files.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root_path = str(Path(self.temp_dir.name).resolve())

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────────
    # 1. Multiple zero-byte files with different names/extensions
    # ─────────────────────────────────────────────────────────────────
    def test_multiple_zero_byte_files_with_different_names_extensions(self):
        """
        Multiple zero-byte files (like notes.txt, readme.md, empty.log, etc.)
        must NOT be grouped as duplicates, despite sharing identical SHA-256 hashes.
        """
        empty_filenames = [
            "notes.txt",
            "notes2.txt",
            "readme.md",
            "empty.log",
            "placeholder.png",
            "script.py",
            "document.docx",
        ]
        for name in empty_filenames:
            fpath = os.path.join(self.root_path, name)
            with open(fpath, "wb") as f:
                pass  # create 0-byte file
            self.assertEqual(os.path.getsize(fpath), 0)

        # Run scan_folder
        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=False)
        self.assertIsNotNone(scan_res.duplicates)

        dups = scan_res.duplicates
        # No duplicate groups should be formed
        self.assertEqual(len(dups.groups), 0)
        self.assertEqual(dups.total_duplicate_groups, 0)
        self.assertEqual(dups.total_duplicate_files, 0)
        self.assertEqual(dups.redundant_copies_count, 0)
        self.assertEqual(dups.total_reclaimable_bytes, 0)
        self.assertEqual(dups.total_reclaimable_formatted, "0 B")
        # All 7 empty files should be recorded as excluded
        self.assertEqual(dups.excluded_empty_files_count, 7)

    # ─────────────────────────────────────────────────────────────────
    # 2. Two non-empty files with identical contents
    # ─────────────────────────────────────────────────────────────────
    def test_two_non_empty_files_with_identical_contents(self):
        """
        Two non-empty files with identical contents must be properly detected
        as duplicates via SHA-256, with correct reclaimable space calculation.
        """
        content = b"TaskPilot Non-Empty Content for Testing SHA-256 Duplicate Detection!"
        content_hash = hashlib.sha256(content).hexdigest()
        content_size = len(content)

        file1 = os.path.join(self.root_path, "original_report.pdf")
        file2 = os.path.join(self.root_path, "copy_of_report.pdf")

        with open(file1, "wb") as f:
            f.write(content)
        with open(file2, "wb") as f:
            f.write(content)

        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=False)
        self.assertIsNotNone(scan_res.duplicates)

        dups = scan_res.duplicates
        self.assertEqual(len(dups.groups), 1)
        self.assertEqual(dups.total_duplicate_groups, 1)
        self.assertEqual(dups.total_duplicate_files, 2)
        self.assertEqual(dups.redundant_copies_count, 1)
        self.assertEqual(dups.total_reclaimable_bytes, content_size)
        self.assertEqual(dups.excluded_empty_files_count, 0)

        group = dups.groups[0]
        self.assertEqual(group.file_hash, content_hash)
        self.assertEqual(group.file_size_bytes, content_size)
        self.assertEqual(group.copy_count, 2)
        self.assertEqual(group.reclaimable_size_bytes, content_size)
        self.assertTrue(group.suggested_retained_path in [file1, file2])

        # Verify suggested retention flag on DuplicateFile models
        retained_count = sum(1 for f in group.files if f.is_suggested_retained)
        self.assertEqual(retained_count, 1)

    # ─────────────────────────────────────────────────────────────────
    # 3. Two non-empty files with different contents
    # ─────────────────────────────────────────────────────────────────
    def test_two_non_empty_files_with_different_contents(self):
        """
        Two non-empty files with different contents (even if identical in byte size)
        must NOT be flagged as duplicates.
        """
        # Case A: Same size, different bytes
        content_a = b"SHARED_SIZE_AAA_12345"
        content_b = b"SHARED_SIZE_BBB_67890"
        self.assertEqual(len(content_a), len(content_b))

        file_a = os.path.join(self.root_path, "file_a.txt")
        file_b = os.path.join(self.root_path, "file_b.txt")

        with open(file_a, "wb") as f:
            f.write(content_a)
        with open(file_b, "wb") as f:
            f.write(content_b)

        # Case B: Different size, different bytes
        file_c = os.path.join(self.root_path, "file_c.txt")
        with open(file_c, "wb") as f:
            f.write(b"completely different length and content")

        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=False)
        self.assertIsNotNone(scan_res.duplicates)

        dups = scan_res.duplicates
        self.assertEqual(len(dups.groups), 0)
        self.assertEqual(dups.total_duplicate_groups, 0)
        self.assertEqual(dups.total_duplicate_files, 0)
        self.assertEqual(dups.redundant_copies_count, 0)
        self.assertEqual(dups.total_reclaimable_bytes, 0)

    # ─────────────────────────────────────────────────────────────────
    # 4. Mixed empty and non-empty files
    # ─────────────────────────────────────────────────────────────────
    def test_mixed_empty_and_non_empty_files(self):
        """
        In a folder containing both empty and non-empty files, only true non-empty
        duplicates must be grouped. Empty files must be completely excluded from
        duplicate groups.
        """
        # 1. Create 4 zero-byte files
        empty_names = ["empty1.txt", "empty2.log", "empty3.csv", "empty4.py"]
        for name in empty_names:
            with open(os.path.join(self.root_path, name), "wb") as f:
                pass

        # 2. Create 2 identical non-empty files (Group 1: 100 bytes)
        jpg_content = b"J" * 100
        jpg_hash = hashlib.sha256(jpg_content).hexdigest()
        with open(os.path.join(self.root_path, "photo1.jpg"), "wb") as f:
            f.write(jpg_content)
        with open(os.path.join(self.root_path, "photo1_copy.jpg"), "wb") as f:
            f.write(jpg_content)

        # 3. Create 3 identical non-empty files (Group 2: 50 bytes)
        data_content = b"D" * 50
        data_hash = hashlib.sha256(data_content).hexdigest()
        with open(os.path.join(self.root_path, "data1.csv"), "wb") as f:
            f.write(data_content)
        with open(os.path.join(self.root_path, "data2.csv"), "wb") as f:
            f.write(data_content)
        with open(os.path.join(self.root_path, "data3.csv"), "wb") as f:
            f.write(data_content)

        # 4. Create 1 unique non-empty file
        with open(os.path.join(self.root_path, "standalone.txt"), "wb") as f:
            f.write(b"unique content")

        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=False)
        self.assertIsNotNone(scan_res.duplicates)

        dups = scan_res.duplicates
        # Exactly 2 duplicate groups: jpg group and data group
        self.assertEqual(len(dups.groups), 2)
        self.assertEqual(dups.total_duplicate_groups, 2)
        # Total duplicate files: 2 jpgs + 3 csvs = 5
        self.assertEqual(dups.total_duplicate_files, 5)
        # Redundant copies: 1 jpg + 2 csvs = 3
        self.assertEqual(dups.redundant_copies_count, 3)
        # Reclaimable bytes: (1 * 100) + (2 * 50) = 200 bytes
        self.assertEqual(dups.total_reclaimable_bytes, 200)
        # Excluded empty files: 4
        self.assertEqual(dups.excluded_empty_files_count, 4)

        # Ensure no empty file appears in any duplicate group
        all_dup_paths = []
        for g in dups.groups:
            for f in g.files:
                all_dup_paths.append(os.path.basename(f.path))
                self.assertGreater(f.size_bytes, 0)

        for empty_name in empty_names:
            self.assertNotIn(empty_name, all_dup_paths)

    # ─────────────────────────────────────────────────────────────────
    # 5. Empty files are excluded from quarantine recommendations
    # ─────────────────────────────────────────────────────────────────
    def test_empty_files_never_in_quarantine_recommendations(self):
        """
        Verify that duplicate groups and files presented for quarantine
        never contain zero-byte files.
        """
        # Create 3 zero-byte files
        for i in range(3):
            with open(os.path.join(self.root_path, f"placeholder_{i}.txt"), "wb") as f:
                pass

        scan_res = scan_folder(self.root_path, detect_duplicates=True, generate_plan=True)
        self.assertIsNotNone(scan_res.duplicates)

        # No groups exist, therefore no quarantine candidates exist
        self.assertEqual(len(scan_res.duplicates.groups), 0)
        for g in scan_res.duplicates.groups:
            for f in g.files:
                self.assertFalse(f.is_suggested_retained)


if __name__ == "__main__":
    unittest.main()
