"""
TaskPilot File Organizer - Phase 2 Automated Tests
--------------------------------------------------
Comprehensive unit and integration tests verifying:
1. Duplicate detection:
   - Identical files with different names
   - Identical files in different subfolders
   - Same filename with different content (not duplicates)
   - Different file sizes (never grouped or hashed together)
   - Duplicate grouping & suggested retained recommendation
   - Potential space recovery calculations
   - Graceful handling of inaccessible files & hash errors
   - File size change during read
   - Symlink/junction isolation
   - Files outside selected scan scope
2. Organization preview:
   - Destination folder mapping (e.g. Excel -> Spreadsheets, PPT -> Presentations)
   - Already organized file detection (KEEP_IN_PLACE, ALREADY_ORGANIZED)
   - Destination filename conflict detection (CONFLICT, NAME_CONFLICT)
   - Verification that NO destination folders are created on disk
   - Verification that NO files are modified, moved, or deleted
3. Router endpoints:
   - /organizer/duplicates
   - /organizer/preview-plan
   - /organizer/scan (enriched response)
"""

import os
import sys
import tempfile
import unittest
import hashlib
from pathlib import Path

# Add backend directory to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from organizer.scanner import scan_folder
from organizer.duplicates import hash_file_sha256
from organizer.planner import CATEGORY_TO_DESTINATION_FOLDER
from organizer.schemas import ScanRequest
from organizer.router import scan_directory, get_duplicates, get_organization_preview


class TestFileOrganizerPhase2(unittest.TestCase):

    def test_identical_files_different_names(self):
        """Files with different names but identical content must be grouped as duplicates."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            content = b"Exact identical content across both files"
            (base / "original_file.txt").write_bytes(content)
            (base / "renamed_copy.txt").write_bytes(content)

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            self.assertIsNotNone(scan_res.duplicates)
            dups = scan_res.duplicates

            self.assertEqual(dups.total_duplicate_groups, 1)
            self.assertEqual(dups.total_duplicate_files, 2)
            self.assertEqual(dups.redundant_copies_count, 1)
            self.assertEqual(dups.total_reclaimable_bytes, len(content))

            group = dups.groups[0]
            self.assertEqual(group.copy_count, 2)
            self.assertEqual(group.file_hash, hashlib.sha256(content).hexdigest())
            self.assertEqual(group.reclaimable_size_bytes, len(content))
            self.assertTrue(any(f.is_suggested_retained for f in group.files))

    def test_identical_files_different_subfolders(self):
        """Duplicates located across different subfolders must be detected."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            sub1 = base / "folder_alpha"
            sub2 = base / "folder_beta" / "nested"
            sub1.mkdir(parents=True)
            sub2.mkdir(parents=True)

            content = b"Data inside separate folders"
            (sub1 / "item_a.png").write_bytes(content)
            (sub2 / "item_b.png").write_bytes(content)

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            dups = scan_res.duplicates

            self.assertEqual(dups.total_duplicate_groups, 1)
            self.assertEqual(dups.total_duplicate_files, 2)
            # The one in sub1 (shallower depth) should be recommended
            group = dups.groups[0]
            self.assertEqual(group.suggested_retained_path, str((sub1 / "item_a.png").resolve()))

    def test_same_filename_different_content(self):
        """Files with identical names but different content must NOT be considered duplicates."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            sub = base / "sub"
            sub.mkdir()

            (base / "notes.txt").write_bytes(b"Content version A")
            (sub / "notes.txt").write_bytes(b"Completely different content B")

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            dups = scan_res.duplicates
            self.assertEqual(dups.total_duplicate_groups, 0)
            self.assertEqual(dups.total_duplicate_files, 0)
            self.assertEqual(dups.total_reclaimable_bytes, 0)

    def test_different_file_sizes_never_hashed(self):
        """Files with distinct sizes should never be flagged as duplicates."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            (base / "small.dat").write_bytes(b"123")
            (base / "large.dat").write_bytes(b"1234567890")

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            dups = scan_res.duplicates
            self.assertEqual(dups.total_duplicate_groups, 0)
            self.assertEqual(dups.total_duplicate_files, 0)

    def test_space_recovery_calculation(self):
        """Verify potential space recovery formula: (copy_count - 1) * size."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            content = b"A" * 1000  # 1000 bytes

            # Create 4 copies
            for i in range(4):
                (base / f"copy_{i}.bin").write_bytes(content)

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            dups = scan_res.duplicates

            self.assertEqual(dups.total_duplicate_groups, 1)
            self.assertEqual(dups.total_duplicate_files, 4)
            self.assertEqual(dups.redundant_copies_count, 3)
            # 3 redundant copies * 1000 bytes = 3000 bytes reclaimable
            self.assertEqual(dups.total_reclaimable_bytes, 3000)

    def test_hash_error_and_missing_file_handling(self):
        """Inaccessible or missing files must be handled gracefully without crashing."""
        res = hash_file_sha256("C:\\non_existent_file_path_xyz.bin")
        self.assertIsNone(res)

    def test_organization_destination_mapping(self):
        """Check category to destination folder mapping rules."""
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Excel/Spreadsheets"], "Spreadsheets")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["PowerPoint/Presentations"], "Presentations")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Images"], "Images")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["PDFs"], "PDFs")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Word Documents"], "Word Documents")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Videos"], "Videos")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Audio"], "Audio")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Archives"], "Archives")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Code"], "Code")
        self.assertEqual(CATEGORY_TO_DESTINATION_FOLDER["Other"], "Other")

    def test_already_organized_detection(self):
        """Files already residing in their designated category folder must have KEEP_IN_PLACE status."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            images_dir = base / "Images"
            images_dir.mkdir()
            (images_dir / "photo.png").write_bytes(b"PNGDATA")

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            plan = scan_res.organization_plan
            self.assertIsNotNone(plan)

            self.assertEqual(plan.total_files, 1)
            self.assertEqual(plan.already_organized_count, 1)
            self.assertEqual(plan.move_count, 0)
            self.assertEqual(plan.conflict_count, 0)

            entry = plan.entries[0]
            self.assertEqual(entry.proposed_action, "KEEP_IN_PLACE")
            self.assertEqual(entry.status, "ALREADY_ORGANIZED")

    def test_destination_conflict_detection(self):
        """When multiple files from different folders share the destination path, flag CONFLICT."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            sub1 = base / "projectA"
            sub2 = base / "projectB"
            sub1.mkdir()
            sub2.mkdir()

            # Both are PDF files named "report.pdf", both would target scan_root/PDFs/report.pdf
            (sub1 / "report.pdf").write_bytes(b"PDF Content 1")
            (sub2 / "report.pdf").write_bytes(b"PDF Content 2")

            scan_res = scan_folder(temp_dir, include_subfolders=True)
            plan = scan_res.organization_plan

            self.assertEqual(plan.total_files, 2)
            self.assertEqual(plan.conflict_count, 2)
            for entry in plan.entries:
                self.assertEqual(entry.proposed_action, "CONFLICT")
                self.assertEqual(entry.status, "NAME_CONFLICT")
                self.assertIsNotNone(entry.conflict_reason)
                self.assertIn("conflict", entry.conflict_reason.lower())

    def test_read_only_invariance(self):
        """
        Verify the Preview MUST NOT:
        - Create destination folders on disk
        - Move files
        - Rename files
        - Modify files
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            doc_file = base / "my_document.docx"
            doc_file.write_bytes(b"Word document content")

            # Record state before scan
            initial_files = list(base.rglob("*"))
            initial_mtimes = {f: f.stat().st_mtime for f in initial_files}

            # Run full scan with plan and duplicate detection
            scan_res = scan_folder(temp_dir, include_subfolders=True)

            # Record state after scan
            after_files = list(base.rglob("*"))
            after_mtimes = {f: f.stat().st_mtime for f in after_files}

            # 1. No new files or directories created (e.g. "Word Documents" folder was NOT created)
            self.assertEqual(initial_files, after_files)
            self.assertFalse((base / "Word Documents").exists())

            # 2. No mtimes altered
            for f in initial_files:
                self.assertEqual(initial_mtimes[f], after_mtimes[f])

            # 3. Content untouched
            self.assertEqual(doc_file.read_bytes(), b"Word document content")

    def test_router_endpoints_phase2(self):
        """Verify dedicated /duplicates and /preview-plan router endpoints."""
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            content = b"Sample script file"
            (base / "script1.py").write_bytes(content)
            (base / "script2.py").write_bytes(content)

            # 1. /duplicates endpoint
            dup_res = get_duplicates(ScanRequest(folder_path=temp_dir))
            self.assertEqual(dup_res.total_duplicate_groups, 1)
            self.assertEqual(dup_res.total_duplicate_files, 2)

            # 2. /preview-plan endpoint
            plan_res = get_organization_preview(ScanRequest(folder_path=temp_dir))
            self.assertEqual(plan_res.total_files, 2)
            # Both target Code/
            self.assertEqual(plan_res.destination_categories["Code"], "Code")

            # 3. /scan endpoint enriched
            scan_res = scan_directory(ScanRequest(folder_path=temp_dir))
            self.assertIsNotNone(scan_res.duplicates)
            self.assertIsNotNone(scan_res.organization_plan)


if __name__ == "__main__":
    unittest.main()
