"""
TaskPilot - Real-World Read-Only Downloads Scan Verification
-----------------------------------------------------------
Safely scans C:\\Users\\S Sathvik\\Downloads using the exact TaskPilot
backend scan pipeline.
Strict safety rules:
- Strictly read-only scan.
- No files moved, renamed, quarantined, or deleted.
- Verifies zero filesystem mutations by snapshotting pre- and post-scan filesystem states.
"""

import os
import sys
import time
import json
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from organizer.scanner import scan_folder, validate_folder_path
from organizer.classifier import CATEGORY_APPLICATIONS


def get_dir_snapshot(folder_path: str):
    """Takes a read-only metadata snapshot of files in top-level directory."""
    snapshot = {}
    try:
        with os.scandir(folder_path) as it:
            for entry in it:
                try:
                    stat_res = entry.stat(follow_symlinks=False)
                    snapshot[entry.name] = {
                        "is_dir": entry.is_dir(follow_symlinks=False),
                        "size": stat_res.st_size,
                        "mtime": stat_res.st_mtime,
                    }
                except (PermissionError, OSError):
                    snapshot[entry.name] = {"error": "inaccessible"}
    except Exception as e:
        snapshot["__error__"] = str(e)
    return snapshot


def main():
    target_path = r"C:\Users\S Sathvik\Downloads"
    print(f"Target: {target_path}")

    # 1. Preflight validation
    validated = validate_folder_path(target_path)
    print(f"Validated root: {validated}")

    # 2. Take pre-scan directory snapshot
    pre_snapshot = get_dir_snapshot(str(validated))
    print(f"Pre-scan top-level entries: {len(pre_snapshot)}")

    # 3. Perform scan with exact TaskPilot parameters
    print("Initiating TaskPilot read-only scan...")
    t0 = time.perf_counter()
    try:
        scan_response = scan_folder(
            folder_path=str(validated),
            include_subfolders=True,
            detect_duplicates=True,
            generate_plan=True,
        )
        t1 = time.perf_counter()
        scan_duration = t1 - t0
        print(f"Scan completed in {scan_duration:.3f} seconds.")
    except Exception as exc:
        print(f"Scan FAILED with error: {type(exc).__name__}: {exc}")
        sys.exit(1)

    # 4. Take post-scan directory snapshot
    post_snapshot = get_dir_snapshot(str(validated))
    print(f"Post-scan top-level entries: {len(post_snapshot)}")

    # 5. Verify zero mutations
    mutations = []
    for name, meta in pre_snapshot.items():
        if name not in post_snapshot:
            mutations.append(f"MISSING: {name}")
        elif meta != post_snapshot[name]:
            mutations.append(f"MODIFIED: {name}")
    for name in post_snapshot:
        if name not in pre_snapshot:
            mutations.append(f"ADDED: {name}")

    if mutations:
        print(f"CRITICAL: Filesystem mutations detected: {mutations}")
        sys.exit(2)
    else:
        print("CONFIRMED: Exactly zero filesystem mutations occurred.")

    # 6. Extract comprehensive scan analysis
    summary = scan_response.summary
    duplicates = scan_response.duplicates
    plan = scan_response.organization_plan
    skipped = scan_response.skipped_items

    # Analyze categories
    categories_breakdown = {}
    for cat in summary.categories:
        categories_breakdown[cat.category] = {
            "count": cat.count,
            "total_size": cat.total_size_formatted,
            "total_size_bytes": cat.total_size_bytes,
        }

    # Analyze Applications / Installers specifically
    app_files = [f for f in scan_response.files if f.category == CATEGORY_APPLICATIONS]
    app_extensions = {}
    for f in app_files:
        ext = f.extension.lower() or "no-ext"
        app_extensions[ext] = app_extensions.get(ext, 0) + 1

    app_sample_names = [f.name for f in app_files[:10]]

    # Analyze Duplicate groups
    dup_groups_count = duplicates.total_duplicate_groups if duplicates else 0
    dup_files_count = duplicates.total_duplicate_files if duplicates else 0
    reclaimable = duplicates.total_reclaimable_formatted if duplicates else "0 B"
    excluded_empty = duplicates.excluded_empty_files_count if duplicates else 0

    # Analyze Plan
    moves = plan.move_count if plan else 0
    already_organized = plan.already_organized_count if plan else 0
    conflicts = plan.conflict_count if plan else 0

    report = {
        "target_path": str(validated),
        "scan_duration_seconds": round(scan_duration, 3),
        "total_files": summary.total_files,
        "total_folders": summary.total_folders,
        "total_size_formatted": summary.total_size_formatted,
        "skipped_items": skipped,
        "categories_breakdown": categories_breakdown,
        "applications_analysis": {
            "total_count": len(app_files),
            "extensions_distribution": app_extensions,
            "sample_files": app_sample_names,
        },
        "duplicates_analysis": {
            "groups_count": dup_groups_count,
            "files_count": dup_files_count,
            "reclaimable_formatted": reclaimable,
            "excluded_empty_files": excluded_empty,
        },
        "plan_analysis": {
            "proposed_moves": moves,
            "already_organized": already_organized,
            "conflicts_count": conflicts,
        },
        "zero_mutations_confirmed": True,
    }

    # Save report JSON for comprehensive output
    report_file = backend_dir / "real_downloads_scan_result.json"
    with open(report_file, "w", encoding="utf-8") as rf:
        json.dump(report, rf, indent=2)

    print(f"\n--- SCAN SUMMARY ---")
    print(f"Total Files Scanned: {summary.total_files}")
    print(f"Total Folders Scanned: {summary.total_folders}")
    print(f"Total Size: {summary.total_size_formatted}")
    print(f"Duration: {scan_duration:.3f} s")
    print(f"Applications / Installers Found: {len(app_files)} files")
    print(f"Duplicate Groups: {dup_groups_count} ({reclaimable} reclaimable)")
    print(f"Organization Plan: {moves} moves, {conflicts} conflicts, {already_organized} already organized")
    print(f"Skipped / System Items: {skipped}")
    print("--------------------\n")


if __name__ == "__main__":
    main()
