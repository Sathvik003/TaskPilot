"""
TaskPilot File Organizer - Large-Scale Scalability Benchmarks
-------------------------------------------------------------
Automated synthetic benchmarks verifying that the entire scanning, classification,
duplicate detection, and organization planning pipeline operates efficiently (O(N))
across large folder trees (500, 5,000, 10,000 files) without freezing or timing out.

Strict Safety Rules Followed:
- Operates ONLY inside isolated temporary directories via tempfile.TemporaryDirectory().
- Never accesses or modifies personal user folders (Downloads, Documents, Desktop).
- Does not modify production or backup databases.
- Cleans up all synthetic benchmark data upon completion.
"""

import sys
import time
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from typing import Dict

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from organizer.scanner import scan_folder
from organizer.duplicates import find_duplicates
from organizer.planner import generate_organization_plan
from organizer.classifier import CATEGORY_APPLICATIONS


# File extension distribution across categories
SAMPLE_EXTENSIONS = [
    ".jpg", ".png", ".pdf", ".docx", ".xlsx", ".pptx",
    ".mp4", ".mp3", ".zip", ".py", ".js", ".txt",
    ".exe", ".msi", ".apk", ".iso"
]


def populate_synthetic_tree(
    root_path: Path,
    total_files: int,
    num_subfolders: int,
    num_duplicate_pairs: int = 10,
    num_zero_byte_files: int = 10,
    num_name_collisions: int = 10,
) -> Dict[str, any]:
    """
    Populates an isolated directory with synthetic files exhibiting realistic
    diversity: deep nesting, duplicates, zero-byte files, name collisions across subfolders,
    and application installers (.exe, .msi, .apk).
    """
    subfolder_paths = [root_path]
    for i in range(num_subfolders):
        sub = root_path / f"subfolder_{i % 10}" / f"nested_{i}"
        sub.mkdir(parents=True, exist_ok=True)
        subfolder_paths.append(sub)

    past_time = time.time() - 3600  # 1 hour in the past to avoid recent file buffer

    created_files = 0
    duplicate_sources = []
    
    # 1. Create duplicate source files first
    for d in range(num_duplicate_pairs):
        target_dir = subfolder_paths[d % len(subfolder_paths)]
        file_path = target_dir / f"dup_source_{d}.pdf"
        content = f"DUPLICATE_CONTENT_PAYLOAD_FOR_PAIR_{d}_{'X' * 256}".encode("utf-8")
        file_path.write_bytes(content)
        duplicate_sources.append((d, file_path, content))
        created_files += 1

    # 2. Create duplicate target files (same content & size in different folders)
    for d, _, content in duplicate_sources:
        target_dir = subfolder_paths[(d + 3) % len(subfolder_paths)]
        file_path = target_dir / f"dup_copy_{d}_duplicate.pdf"
        file_path.write_bytes(content)
        created_files += 1

    # 3. Create zero-byte files (excluded from duplicate detection)
    for z in range(num_zero_byte_files):
        target_dir = subfolder_paths[z % len(subfolder_paths)]
        file_path = target_dir / f"empty_file_{z}.txt"
        file_path.write_bytes(b"")
        created_files += 1

    # 4. Create name collision files (identical filename across different folders)
    collision_names = [f"shared_name_{c % 5}.docx" for c in range(num_name_collisions)]
    for idx, col_name in enumerate(collision_names):
        target_dir = subfolder_paths[(idx * 7) % len(subfolder_paths)]
        file_path = target_dir / col_name
        # Add distinct content so they are NOT hash duplicates, just name conflicts
        file_path.write_bytes(f"Collision file content distinct {idx}_{'Y' * 128}".encode("utf-8"))
        created_files += 1

    # 5. Fill remaining files across subfolders with diverse extensions
    while created_files < total_files:
        ext = SAMPLE_EXTENSIONS[created_files % len(SAMPLE_EXTENSIONS)]
        target_dir = subfolder_paths[created_files % len(subfolder_paths)]
        file_name = f"synthetic_file_{created_files:06d}{ext}"
        file_path = target_dir / file_name
        # Realistic diverse file distribution with varied sizes and unique contents
        content_size = 128 + (created_files % 400) * 16
        prefix = f"FILE_{created_files}_".encode("ascii")
        file_path.write_bytes(prefix + b"X" * max(0, content_size - len(prefix)))
        created_files += 1

    return {
        "total_files": created_files,
        "subfolders": len(subfolder_paths),
        "duplicate_pairs": num_duplicate_pairs,
        "zero_byte_files": num_zero_byte_files,
        "name_collisions": num_name_collisions,
    }


class TestScalabilityBenchmarks(unittest.TestCase):
    """
    Measures traversal, classification, duplicate detection, and planning separately
    with actual recorded timings across 500, 5,000, and 10,000 files.
    """

    def _run_benchmark(self, file_count: int, num_subfolders: int, num_duplicates: int):
        with tempfile.TemporaryDirectory(prefix=f"taskpilot_scale_{file_count}_") as tmpdir:
            root_path = Path(tmpdir).resolve()
            
            # Setup synthetic data
            meta = populate_synthetic_tree(
                root_path=root_path,
                total_files=file_count,
                num_subfolders=num_subfolders,
                num_duplicate_pairs=num_duplicates,
                num_zero_byte_files=max(5, num_duplicates // 2),
                num_name_collisions=max(5, num_duplicates // 2),
            )

            # Stage 1: Traversal & Metadata Collection & Classification
            t0 = time.perf_counter()
            scan_res_no_dup_no_plan = scan_folder(
                folder_path=str(root_path),
                include_subfolders=True,
                detect_duplicates=False,
                generate_plan=False,
                recent_buffer_seconds=0,
            )
            t_traversal = time.perf_counter() - t0

            scanned_files = scan_res_no_dup_no_plan.files

            # Stage 2: Duplicate Detection & Hashing
            t0 = time.perf_counter()
            dup_res = find_duplicates(scanned_files, str(root_path))
            t_duplicates = time.perf_counter() - t0

            # Stage 3: Organization Planning & Conflict Resolution
            t0 = time.perf_counter()
            plan_res = generate_organization_plan(scanned_files, str(root_path))
            t_planning = time.perf_counter() - t0

            # Stage 4: End-to-End Pipeline (full scan_folder call with memory tracking)
            tracemalloc.start()
            t0 = time.perf_counter()
            full_scan_res = scan_folder(
                folder_path=str(root_path),
                include_subfolders=True,
                detect_duplicates=True,
                generate_plan=True,
                recent_buffer_seconds=0,
            )
            t_full_scan = time.perf_counter() - t0
            current_mem, peak_mem = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            # Record results
            metrics = {
                "file_count": file_count,
                "subfolder_count": num_subfolders,
                "traversal_time_s": round(t_traversal, 4),
                "duplicate_detection_time_s": round(t_duplicates, 4),
                "planning_time_s": round(t_planning, 4),
                "full_pipeline_time_s": round(t_full_scan, 4),
                "peak_memory_mb": round(peak_mem / (1024 * 1024), 2),
                "move_count": plan_res.move_count,
                "conflict_count": plan_res.conflict_count,
                "duplicate_groups": dup_res.total_duplicate_groups,
                "reclaimable_bytes": dup_res.total_reclaimable_bytes,
            }

            print(f"\n==================================================")
            print(f"BENCHMARK RESULT FOR {file_count:,} FILES ({num_subfolders} subfolders):")
            print(f"  • Directory Traversal & Metadata: {metrics['traversal_time_s']:.4f} s")
            print(f"  • Duplicate Detection & Hashing: {metrics['duplicate_detection_time_s']:.4f} s")
            print(f"  • Plan Generation & Conflict Res: {metrics['planning_time_s']:.4f} s")
            print(f"  • Full End-to-End Pipeline Scan:  {metrics['full_pipeline_time_s']:.4f} s")
            print(f"  • Peak Memory Consumption:       {metrics['peak_memory_mb']:.2f} MB")
            print(f"  • Proposed Moves: {metrics['move_count']} | Conflicts: {metrics['conflict_count']}")
            print(f"  • Duplicate Groups: {metrics['duplicate_groups']}")
            print(f"==================================================")

            self.assertEqual(len(scanned_files), file_count, f"Expected {file_count} files, got {len(scanned_files)}")

            # Verify Application category classification and planning
            app_files = [f for f in scanned_files if f.category == CATEGORY_APPLICATIONS]
            self.assertGreater(len(app_files), 0, "Expected Applications / Installers files to be categorized")
            for app_f in app_files:
                self.assertIn(app_f.extension.lower(), [".exe", ".msi", ".apk"])

            app_plans = [e for e in plan_res.entries if e.category == CATEGORY_APPLICATIONS]
            self.assertGreater(len(app_plans), 0, "Expected plan entries for Applications")
            for ap in app_plans:
                self.assertEqual(ap.destination_folder, "Applications")

            # Verify Duplicate Detection correctly grouped duplicate pairs
            self.assertGreaterEqual(
                dup_res.total_duplicate_groups,
                num_duplicates,
                f"Expected at least {num_duplicates} duplicate groups"
            )

            return metrics

    def test_benchmark_500_files(self):
        """Tier 1: 500 files across 20 subfolders."""
        metrics = self._run_benchmark(file_count=500, num_subfolders=20, num_duplicates=10)
        # Scalability assertions: 500 files must complete well within 2.5 seconds
        self.assertLess(metrics["full_pipeline_time_s"], 2.5, "500-file scan took longer than 2.5s")
        self.assertLess(metrics["planning_time_s"], 1.0, "500-file planning took longer than 1.0s")

    def test_benchmark_5000_files(self):
        """Tier 2: 5,000 files across 50 subfolders."""
        metrics = self._run_benchmark(file_count=5000, num_subfolders=50, num_duplicates=50)
        # Scalability assertions: 5,000 files must complete within 15.0 seconds
        self.assertLess(metrics["full_pipeline_time_s"], 15.0, "5,000-file scan took longer than 15.0s")
        self.assertLess(metrics["planning_time_s"], 3.0, "5,000-file planning took longer than 3.0s")

    def test_benchmark_10000_files(self):
        """Tier 3: 10,000 files across 100 subfolders."""
        metrics = self._run_benchmark(file_count=10000, num_subfolders=100, num_duplicates=100)
        # Scalability assertions: 10,000 files must complete within 40.0 seconds
        self.assertLess(metrics["full_pipeline_time_s"], 40.0, "10,000-file scan took longer than 40.0s")
        self.assertLess(metrics["planning_time_s"], 5.0, "10,000-file planning took longer than 5.0s")
        self.assertLess(metrics["peak_memory_mb"], 150.0, "10,000-file peak memory exceeded 150 MB")


if __name__ == "__main__":
    unittest.main()
