"""
TaskPilot File Organizer - Organization Planner Module
------------------------------------------------------
Generates a strictly read-only preview of proposed file organization.
Rules:
- Maps categories to standardized destination subfolder names.
- Never creates destination folders on disk during preview generation.
- Never moves, renames, modifies, or deletes any files.
- Detects if a file is already appropriately organized in its category folder.
- Detects filename conflicts at the proposed destination (preventing overwrites).
- Never silently renames files; presents conflicts clearly for user decision.
"""

import os
from typing import List, Dict, Tuple
from collections import defaultdict

from .classifier import (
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
    evaluate_organization_eligibility,
)
from .utils import (
    is_windows_reserved_name,
    has_trailing_dots_or_spaces,
    is_unsafe_or_system_file,
)
from .schemas import ScannedFile, OrganizationEntry, OrganizationSummary


# Official destination folder mapping specified for TaskPilot
CATEGORY_TO_DESTINATION_FOLDER: Dict[str, str] = {
    CATEGORY_IMAGES: "Images",
    CATEGORY_PDFS: "PDFs",
    CATEGORY_WORD: "Word Documents",
    CATEGORY_EXCEL: "Spreadsheets",
    CATEGORY_POWERPOINT: "Presentations",
    CATEGORY_VIDEOS: "Videos",
    CATEGORY_AUDIO: "Audio",
    CATEGORY_ARCHIVES: "Archives",
    CATEGORY_CODE: "Code",
    CATEGORY_APPLICATIONS: "Applications",
    CATEGORY_OTHER: "Other",
}


def get_proposed_destination(scan_root: str, category: str, filename: str) -> Tuple[str, str]:
    """
    Computes the proposed destination folder name and full path for a file.
    Does NOT create any directory on disk.
    Returns: (destination_folder_name, full_destination_path)
    """
    dest_folder = CATEGORY_TO_DESTINATION_FOLDER.get(category, "Other")
    dest_path = os.path.join(scan_root, dest_folder, filename)
    return dest_folder, os.path.normpath(dest_path)


def generate_organization_plan(
    files: List[ScannedFile],
    scan_root: str,
) -> OrganizationSummary:
    """
    Analyzes scanned files and builds a comprehensive organization preview.
    - Identifies already organized files.
    - Identifies destination filename collisions among candidate files.
    - Identifies collisions with existing files already at destination.
    - Read-only: touches no filesystem metadata.
    """
    # Exclude unsafe active downloads, temp files, and system metadata files
    valid_files = [f for f in files if not is_unsafe_or_system_file(f.name)]
    norm_scan_root = os.path.normpath(scan_root)

    # Evaluate each file's organization eligibility independently of scan/duplicate detection
    eligibility_map: Dict[int, Tuple[bool, str | None, str | None]] = {}
    dest_path_to_files: Dict[str, List[ScannedFile]] = defaultdict(list)

    # First pass: map ONLY organization-eligible files to proposed destinations for conflict detection
    for f in valid_files:
        can_org = getattr(f, "can_organize", True)
        reason = getattr(f, "organization_exclusion_reason", None)
        excl_cat = getattr(f, "exclusion_category", None)
        if can_org:
            # Fallback check if ScannedFile was constructed directly outside scan_folder
            can_org, fb_reason, fb_cat = evaluate_organization_eligibility(f.name, f.extension)
            if not can_org:
                reason = reason or fb_reason
                excl_cat = excl_cat or fb_cat
        eligibility_map[id(f)] = (can_org, reason, excl_cat)
        if can_org:
            _, dest_path = get_proposed_destination(norm_scan_root, f.category, f.name)
            dest_path_to_files[dest_path.lower()].append(f)

    # Precompute sample location descriptions for conflicting destinations in O(N) time
    # (Avoids quadratic O(N^2) loops when many files share the same destination name)
    conflict_samples: Dict[str, str] = {}
    for dest_key, candidates in dest_path_to_files.items():
        if len(candidates) > 1:
            sample_dirs: List[str] = []
            for c in candidates:
                p_name = os.path.basename(os.path.dirname(c.path)) or "root"
                if p_name not in sample_dirs:
                    sample_dirs.append(p_name)
                if len(sample_dirs) >= 3:
                    break
            conflict_samples[dest_key] = ", ".join(sample_dirs)

    entries: List[OrganizationEntry] = []
    eligible_count = 0
    move_count = 0
    already_organized_count = 0
    conflict_count = 0
    excluded_count = 0
    exclusion_breakdown: Dict[str, int] = defaultdict(int)

    # Second pass: determine action, status, exclusions, and conflicts
    for f in valid_files:
        dest_folder, dest_path = get_proposed_destination(norm_scan_root, f.category, f.name)
        file_norm_path = os.path.normpath(f.path)
        file_dir = os.path.dirname(file_norm_path)
        dest_dir = os.path.dirname(dest_path)

        can_org, org_reason, excl_cat = eligibility_map[id(f)]

        if not can_org:
            action = "EXCLUDE"
            status = "EXCLUDED_UNSAFE"
            conflict_reason = org_reason or "Excluded from automatic organization for safety."
            excl_key = excl_cat or "unsafe_or_system"
            excluded_count += 1
            exclusion_breakdown[excl_key] += 1
            entries.append(
                OrganizationEntry(
                    original_path=file_norm_path,
                    filename=f.name,
                    category=f.category,
                    destination_folder=dest_folder,
                    proposed_destination_path=file_norm_path,
                    proposed_action=action,
                    status=status,
                    size_bytes=f.size_bytes,
                    size_formatted=f.size_formatted,
                    conflict_reason=conflict_reason,
                    exclusion_category=excl_key,
                )
            )
            continue

        eligible_count += 1

        # 1. Check if already appropriately organized
        is_already_organized = (file_dir.lower() == dest_dir.lower())

        # 2. Check for conflicts: multiple files vying for the same destination path
        conflicting_candidates = dest_path_to_files[dest_path.lower()]
        has_multiple_sources = len(conflicting_candidates) > 1

        if is_already_organized:
            if has_multiple_sources:
                # Another file is trying to move into this already organized file's spot!
                action = "KEEP_IN_PLACE"
                status = "ALREADY_ORGANIZED"
                conflict_reason = (
                    f"File is already organized, but {len(conflicting_candidates) - 1} other file(s) "
                    f"have the same name and target this location."
                )
            else:
                action = "KEEP_IN_PLACE"
                status = "ALREADY_ORGANIZED"
                conflict_reason = None
            already_organized_count += 1

        elif is_windows_reserved_name(f.name):
            action = "CONFLICT"
            status = "NAME_CONFLICT"
            conflict_count += 1
            conflict_reason = (
                f"Unsafe filename: '{f.name}' matches a Windows reserved device name (CON, PRN, AUX, NUL, COM1-9, LPT1-9) "
                f"and cannot be safely organized."
            )

        elif has_trailing_dots_or_spaces(f.name):
            action = "CONFLICT"
            status = "NAME_CONFLICT"
            conflict_count += 1
            conflict_reason = (
                f"Unsafe filename: '{f.name}' ends with a trailing dot or space, which is unsupported on Windows."
            )

        elif has_multiple_sources:
            # Conflict: more than one file would share this exact destination
            action = "CONFLICT"
            status = "NAME_CONFLICT"
            conflict_count += 1
            sample_str = conflict_samples.get(dest_path.lower(), "")
            conflict_reason = (
                f"Destination filename conflict: {len(conflicting_candidates)} files named '{f.name}' "
                f"would target '{dest_folder}/' (found in: {sample_str})."
            )

        else:
            # Ready to move
            action = "MOVE"
            status = "PENDING_MOVE"
            conflict_reason = None
            move_count += 1

        entries.append(
            OrganizationEntry(
                original_path=file_norm_path,
                filename=f.name,
                category=f.category,
                destination_folder=dest_folder,
                proposed_destination_path=dest_path,
                proposed_action=action,
                status=status,
                size_bytes=f.size_bytes,
                size_formatted=f.size_formatted,
                conflict_reason=conflict_reason,
                exclusion_category=None,
            )
        )

    # Sort entries: conflicts first, then pending moves, then excluded safety items, then already organized
    status_priority = {"NAME_CONFLICT": 0, "PENDING_MOVE": 1, "EXCLUDED_UNSAFE": 2, "ALREADY_ORGANIZED": 3}
    entries.sort(key=lambda e: (status_priority.get(e.status, 4), e.destination_folder, e.filename))

    return OrganizationSummary(
        total_files=len(entries),
        eligible_count=eligible_count,
        move_count=move_count,
        already_organized_count=already_organized_count,
        conflict_count=conflict_count,
        excluded_count=excluded_count,
        exclusion_breakdown=dict(exclusion_breakdown),
        destination_categories=CATEGORY_TO_DESTINATION_FOLDER,
        entries=entries,
    )
