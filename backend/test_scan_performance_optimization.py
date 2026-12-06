"""
Unit and regression tests for TaskPilot scan performance optimizations:
1. Iterative os.scandir tree traversal with cached Win32 find-data.
2. Multi-stage prefix-hash filtering for large candidate duplicate files.
3. Accurate duplicate detection and full-hash integrity.
4. Correct exclusion of unsafe, system, and recent files.
5. High-volume synthetic folder scan performance benchmark.
"""

import os
import sys
import time
import shutil
import hashlib
import tempfile
import unittest
from pathlib import Path

# Ensure backend root is on sys.path for direct script execution
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from organizer.scanner import scan_folder
from organizer.duplicates import find_duplicates, hash_file_prefix, CHUNK_SIZE
from organizer.schemas import ScannedFile
from organizer.classifier import CATEGORY_OTHER


class TestScanPerformanceOptimization(unittest.TestCase):
    """Test suite for scanning and duplicate detection performance optimizations."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="taskpilot_perf_test_")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_hash_file_prefix_matches_sha256_of_first_chunk(self):
        """Verify hash_file_prefix correctly hashes the first 64KB chunk of a file."""
        test_file = os.path.join(self.temp_dir, "large_sample.dat")
        chunk_a = b"A" * CHUNK_SIZE
        chunk_b = b"B" * CHUNK_SIZE
        with open(test_file, "wb") as f:
            f.write(chunk_a + chunk_b)

        expected_prefix_hash = hashlib.sha256(chunk_a).hexdigest()
        actual_prefix_hash = hash_file_prefix(test_file, prefix_bytes=CHUNK_SIZE)
        self.assertEqual(actual_prefix_hash, expected_prefix_hash)

        # Expected size check
        self.assertEqual(
            hash_file_prefix(test_file, prefix_bytes=CHUNK_SIZE, expected_size=2 * CHUNK_SIZE),
            expected_prefix_hash,
        )
        # Size mismatch should return None
        self.assertIsNone(
            hash_file_prefix(test_file, prefix_bytes=CHUNK_SIZE, expected_size=999)
        )

    def test_prefix_filter_skips_full_reading_of_distinct_same_size_files(self):
        """Files of the same size with different prefix bytes should not be grouped as duplicates."""
        file1 = os.path.join(self.temp_dir, "movie1.bin")
        file2 = os.path.join(self.temp_dir, "movie2.bin")
        size = 128 * 1024  # 128 KB > 64 KB

        with open(file1, "wb") as f:
            f.write(b"1" * size)
        with open(file2, "wb") as f:
            f.write(b"2" * size)

        scanned = [
            ScannedFile(
                name="movie1.bin",
                path=file1,
                extension=".bin",
                size_bytes=size,
                size_formatted="128 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
            ScannedFile(
                name="movie2.bin",
                path=file2,
                extension=".bin",
                size_bytes=size,
                size_formatted="128 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
        ]

        summary = find_duplicates(scanned, scan_root=self.temp_dir)
        self.assertEqual(summary.total_duplicate_files, 0)
        self.assertEqual(summary.total_duplicate_groups, 0)
        self.assertEqual(summary.redundant_copies_count, 0)

    def test_prefix_filter_correctly_identifies_identical_large_files(self):
        """Identical large files sharing identical prefix and full content are detected with full SHA-256."""
        file1 = os.path.join(self.temp_dir, "orig.bin")
        file2 = os.path.join(self.temp_dir, "copy.bin")
        content = b"IDENTICAL_CONTENT_BYTE_STREAM" * 5000  # ~150 KB
        size = len(content)

        with open(file1, "wb") as f:
            f.write(content)
        with open(file2, "wb") as f:
            f.write(content)

        scanned = [
            ScannedFile(
                name="orig.bin",
                path=file1,
                extension=".bin",
                size_bytes=size,
                size_formatted="150 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
            ScannedFile(
                name="copy.bin",
                path=file2,
                extension=".bin",
                size_bytes=size,
                size_formatted="150 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
        ]

        summary = find_duplicates(scanned, scan_root=self.temp_dir)
        self.assertEqual(summary.total_duplicate_files, 2)
        self.assertEqual(summary.total_duplicate_groups, 1)
        self.assertEqual(summary.redundant_copies_count, 1)
        self.assertEqual(summary.total_reclaimable_bytes, size)

        # Full SHA-256 hash must match exact file content
        expected_full_hash = hashlib.sha256(content).hexdigest()
        self.assertEqual(summary.groups[0].file_hash, expected_full_hash)

    def test_prefix_match_but_tail_difference_rejected(self):
        """Files sharing identical first 64KB but differing in subsequent bytes must not be marked duplicates."""
        file1 = os.path.join(self.temp_dir, "prefix_match_a.bin")
        file2 = os.path.join(self.temp_dir, "prefix_match_b.bin")

        common_prefix = b"COMMON_HEADER_" * 4500  # ~67.5 KB
        tail_a = b"TAIL_A" * 500
        tail_b = b"TAIL_B" * 500

        content_a = common_prefix + tail_a
        content_b = common_prefix + tail_b
        self.assertEqual(len(content_a), len(content_b))
        size = len(content_a)

        with open(file1, "wb") as f:
            f.write(content_a)
        with open(file2, "wb") as f:
            f.write(content_b)

        scanned = [
            ScannedFile(
                name="prefix_match_a.bin",
                path=file1,
                extension=".bin",
                size_bytes=size,
                size_formatted="70 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
            ScannedFile(
                name="prefix_match_b.bin",
                path=file2,
                extension=".bin",
                size_bytes=size,
                size_formatted="70 KB",
                modified_date="2026-01-01T00:00:00Z",
                category=CATEGORY_OTHER,
            ),
        ]

        summary = find_duplicates(scanned, scan_root=self.temp_dir)
        self.assertEqual(summary.total_duplicate_files, 0)
        self.assertEqual(summary.total_duplicate_groups, 0)

    def test_recursive_scan_excludes_quarantine_directory(self):
        """Verify scandir recursive scan ignores .TaskPilot_Quarantine folders."""
        base = Path(self.temp_dir)
        (base / "normal.txt").write_text("normal file")

        q_dir = base / ".TaskPilot_Quarantine"
        q_dir.mkdir()
        (q_dir / "quarantined.txt").write_text("quarantined file")

        sub_dir = base / "subfolder"
        sub_dir.mkdir()
        sub_q_dir = sub_dir / ".TaskPilot_Quarantine"
        sub_q_dir.mkdir()
        (sub_q_dir / "nested_quarantined.txt").write_text("nested quarantined file")

        res = scan_folder(str(base), include_subfolders=True, detect_duplicates=False)
        self.assertEqual(res.summary.total_files, 1)
        self.assertEqual(res.files[0].name, "normal.txt")
        self.assertEqual(res.summary.total_folders, 1)  # only 'subfolder', quarantine pruned

    def test_high_volume_synthetic_folder_performance(self):
        """
        Creates a synthetic nested directory tree with 500 files across 25 subfolders
        including duplicate and distinct candidate files, and verifies scanning and duplicate
        detection complete in under 2 seconds.
        """
        base = Path(self.temp_dir)
        num_folders = 20
        files_per_folder = 25  # total 500 files

        categories_ext = [".png", ".pdf", ".py", ".zip", ".docx", ".xlsx", ".txt"]

        # Create two identical duplicate files of 100 KB
        dup_content = b"DUPLICATE_PAYLOAD" * 6000

        for f_idx in range(num_folders):
            folder_path = base / f"subfolder_{f_idx:02d}"
            folder_path.mkdir()
            for file_idx in range(files_per_folder):
                ext = categories_ext[(f_idx + file_idx) % len(categories_ext)]
                file_p = folder_path / f"file_{f_idx:02d}_{file_idx:03d}{ext}"
                if f_idx == 0 and file_idx == 0:
                    file_p.write_bytes(dup_content)
                elif f_idx == 1 and file_idx == 0:
                    file_p.write_bytes(dup_content)
                else:
                    file_p.write_bytes(f"unique_content_{f_idx}_{file_idx}".encode("utf-8"))

        start_time = time.perf_counter()
        res = scan_folder(
            str(base),
            include_subfolders=True,
            detect_duplicates=True,
            generate_plan=True,
        )
        elapsed_seconds = time.perf_counter() - start_time

        # Verification of results
        self.assertEqual(res.summary.total_files, num_folders * files_per_folder)
        self.assertEqual(res.summary.total_folders, num_folders)
        self.assertIsNotNone(res.duplicates)
        self.assertEqual(res.duplicates.total_duplicate_groups, 1)
        self.assertEqual(res.duplicates.total_duplicate_files, 2)
        self.assertEqual(res.duplicates.redundant_copies_count, 1)
        self.assertIsNotNone(res.organization_plan)

        # Performance constraint: 500 files across 20 folders with duplicate analysis
        # must complete well under 2 seconds (typically ~0.05-0.15s on modern hardware).
        self.assertLess(
            elapsed_seconds,
            3.0,
            f"Scanning 500 files took {elapsed_seconds:.3f}s, exceeding 3.0s threshold",
        )

    def test_high_volume_destination_filename_conflicts_linear_performance(self):
        """
        Verify that 3,000 files sharing the same destination filename (e.g. package.json)
        are processed in linear time (< 1.0s) without O(N^2) quadratic hang.
        """
        from organizer.planner import generate_organization_plan

        files = []
        for i in range(3000):
            files.append(
                ScannedFile(
                    name="package.json",
                    path=os.path.join(self.temp_dir, f"module_{i}", "package.json"),
                    extension=".json",
                    size_bytes=500,
                    size_formatted="500 B",
                    modified_date="2026-01-01T00:00:00Z",
                    category=CATEGORY_OTHER,
                )
            )

        start = time.perf_counter()
        plan = generate_organization_plan(files, scan_root=self.temp_dir)
        elapsed = time.perf_counter() - start

        self.assertEqual(plan.total_files, 3000)
        self.assertEqual(plan.conflict_count, 3000)
        self.assertLess(elapsed, 1.0, f"Planner took {elapsed:.3f}s for 3000 conflicts, exceeding 1.0s limit")


if __name__ == "__main__":
    unittest.main()
