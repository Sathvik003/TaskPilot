"""
TaskPilot File Organizer - Local Folder Scanner
-----------------------------------------------
Scans only explicitly user-selected folders with strict safety constraints:
- Read-only operations: no files are moved, deleted, or altered.
- Does not follow symlinks/junctions outside the target directory.
- Strictly refuses Windows system folders and drive roots.
- Gracefully handles inaccessible files and permission errors.
"""

import os
import re
from pathlib import Path
from datetime import datetime, timezone
from typing import List, Dict, Set, Optional, Callable, Any

from .classifier import (
    classify_file_extension,
    ALL_CATEGORIES,
    evaluate_organization_eligibility,
    is_installed_app_directory_signature,
)
from .utils import (
    format_size,
    is_device_or_unsafe_path,
    has_alternate_data_stream,
    is_unc_path,
    is_unsafe_or_system_file,
    is_file_modified_recently,
    is_windows_reserved_name,
    has_trailing_dots_or_spaces,
    get_recent_file_buffer_seconds,
    get_central_duplicates_dir,
    get_empty_section_dir,
    get_empty_files_dir,
    get_empty_folders_dir,
)
from .schemas import (
    ScannedFile,
    CategorySummary,
    ScanSummary,
    ScanResponse,
    EmptyFileItem,
    EmptyFolderItem,
    EmptySummary,
)
from .duplicates import find_duplicates
from .planner import generate_organization_plan


def get_forbidden_system_paths() -> Set[str]:
    """
    Returns a set of canonical, normalized paths that should NEVER be scanned,
    such as Windows system directories, AppData, and root volume metadata.
    """
    forbidden = set()

    # Windows root system directory (typically C:\Windows)
    sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if sys_root:
        forbidden.add(str(Path(sys_root).resolve()).lower())

    # Program Files
    prog_files = os.environ.get("ProgramFiles")
    if prog_files:
        forbidden.add(str(Path(prog_files).resolve()).lower())

    prog_files_x86 = os.environ.get("ProgramFiles(x86)")
    if prog_files_x86:
        forbidden.add(str(Path(prog_files_x86).resolve()).lower())

    # ProgramData
    prog_data = os.environ.get("ProgramData")
    if prog_data:
        forbidden.add(str(Path(prog_data).resolve()).lower())

    # AppData (Roaming and Local)
    appdata = os.environ.get("APPDATA")
    if appdata:
        forbidden.add(str(Path(appdata).resolve()).lower())

    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        forbidden.add(str(Path(localappdata).resolve()).lower())

    # User profile AppData explicitly
    try:
        home_appdata = Path.home() / "AppData"
        forbidden.add(str(home_appdata.resolve()).lower())
    except Exception:
        pass

    if os.name != "nt":
        forbidden |= get_posix_forbidden_paths()

    return forbidden


# macOS and Linux system locations (the counterpart of C:\Windows, Program Files and
# ProgramData). External drives below /Volumes, /media and /mnt stay selectable.
POSIX_SYSTEM_DIRS = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/opt", "/proc",
    "/root", "/run", "/sbin", "/snap", "/srv", "/sys", "/usr", "/var", "/tmp", "/private",
    "/cores", "/System", "/Library", "/Applications", "/nix", "/lost+found",
)
# Per-user application data and settings (the counterpart of AppData).
POSIX_HOME_DIRS = ("Library", "Applications", "snap")


def get_posix_forbidden_paths(home: Optional[Path] = None) -> Set[str]:
    forbidden = set()
    for raw in POSIX_SYSTEM_DIRS:
        p = Path(raw)
        forbidden.add(raw.lower())
        try:
            forbidden.add(str(p.resolve()).lower())  # /var -> /private/var on macOS
        except Exception:
            pass
    try:
        home = (home or Path.home()).resolve()
    except Exception:
        return forbidden
    for name in POSIX_HOME_DIRS:
        forbidden.add(str(home / name).lower())
    return forbidden


def is_posix_hidden_home_dir(resolved: Path, home: Optional[Path] = None) -> bool:
    """True for anything inside a hidden folder of the home folder (~/.config, ~/.ssh,
    ~/.local, ~/.cache, ...): where macOS and Linux keep settings, keys and app data."""
    try:
        home = (home or Path.home()).resolve()
        rel = resolved.relative_to(home)
    except Exception:
        return False
    return bool(rel.parts) and rel.parts[0].startswith(".")


def validate_folder_path(path_str: str) -> Path:
    """
    Validates that a provided folder path is safe, exists, and is a directory.
    Rejects drive roots (e.g. C:\\), Windows system directories, and the user profile root.
    """
    if not path_str or not path_str.strip():
        raise ValueError("Please select or provide a folder path to scan.")

    clean_path = path_str.strip().strip('"').strip("'").strip()

    # Pre-resolution validation: strictly reject bare drive specifiers (e.g. 'C:', 'D:', 'c:')
    if re.match(r"^[a-zA-Z]:$", clean_path):
        raise ValueError(
            "Scanning a bare drive path or drive root (e.g. 'C:') is not permitted for safety and performance reasons. "
            "Please select a specific folder such as Downloads, Documents, or Desktop."
        )

    if is_device_or_unsafe_path(clean_path):
        raise ValueError("Device namespace paths (\\\\?\\ or \\\\.\\) are not supported.")

    if has_alternate_data_stream(clean_path):
        raise ValueError("Alternate data stream paths (':') are prohibited.")

    if is_unc_path(clean_path):
        raise ValueError("UNC network share paths are not supported for local folder organization.")

    try:
        resolved = Path(clean_path).resolve()
    except Exception as exc:
        raise ValueError(f"Invalid path format provided: {str(exc)}")

    # 1. Existence and Directory check
    if not resolved.exists():
        raise ValueError("The selected folder does not exist on this computer.")

    if not resolved.is_dir():
        raise ValueError("The selected path is a file, not a folder. Please select a directory.")

    # 2. Drive root protection (e.g. C:\ or D:\)
    # On Windows, drive roots have resolved.parent == resolved or anchor == str(resolved)
    if str(resolved) == resolved.anchor or str(resolved).rstrip("\\/") == resolved.anchor.rstrip("\\/"):
        raise ValueError(
            "Scanning an entire drive root is not permitted for safety and performance reasons. "
            "Please select a specific folder such as Downloads, Documents, or Desktop."
        )

    resolved_lower = str(resolved).lower()

    # 3. User profile root protection (USERPROFILE / Path.home())
    # Users should select a specific child folder (e.g. Downloads, Documents, Desktop),
    # not their entire user directory containing credentials, NTUSER.DAT, and application configs.
    try:
        user_home = Path.home().resolve()
        user_home_lower = str(user_home).lower()
        users_parent_lower = str(user_home.parent.resolve()).lower()
    except Exception:
        user_home_lower = ""
        users_parent_lower = ""

    if user_home_lower and resolved_lower == user_home_lower:
        raise ValueError(
            "Scanning the entire user profile root directory is strictly prohibited for safety. "
            "Please select a specific folder such as Downloads, Documents, or Desktop."
        )

    if users_parent_lower and resolved_lower == users_parent_lower:
        raise ValueError(
            "Scanning the Users directory root is strictly prohibited. "
            "Please select a specific personal folder."
        )

    # 4. Check for system volume, recovery, recycle bin, or Windows.old folders
    name_lower = resolved.name.lower()
    if name_lower in {
        "system volume information",
        "$recycle.bin",
        "recovery",
        "pagefile.sys",
        "windows.old",
        "inetpub",
        "perflogs",
    }:
        raise ValueError("Access to Windows system, volume, recovery, Windows.old, or backup folders is strictly prohibited.")

    # Also check if any parent is Windows.old
    for parent in resolved.parents:
        if parent.name.lower() == "windows.old":
            raise ValueError("Access to Windows.old backup directories is strictly prohibited.")

    # 5. System directories protection (Windows, Program Files, AppData, etc.)
    # Exception: allow isolated temporary subdirectories created in the system temp directory
    try:
        import tempfile
        system_temp = str(Path(tempfile.gettempdir()).resolve()).lower()
    except Exception:
        system_temp = ""

    if system_temp and resolved_lower == system_temp:
        raise ValueError(
            "Scanning the entire system temporary directory is not permitted. "
            "Please select a specific folder."
        )

    is_temp_subdir = bool(system_temp and resolved_lower.startswith(system_temp + os.sep.lower()))

    if os.name != "nt" and is_posix_hidden_home_dir(resolved):
        raise ValueError(
            "Scanning hidden settings folders in your home folder (such as .config or .ssh) is not permitted. "
            "Please choose a personal folder such as Downloads, Documents, or Desktop."
        )

    forbidden = get_forbidden_system_paths()
    for sys_dir in forbidden:
        # If inside a temp subdirectory, do not block simply because temp is hosted under AppData\Local\Temp
        if is_temp_subdir and ("appdata" in sys_dir or "local" in sys_dir):
            continue
        # macOS/Linux: the temporary folder itself lives below /tmp, /var or /private; its
        # isolated sub-folders stay usable, as on Windows.
        if os.name != "nt" and is_temp_subdir and (system_temp == sys_dir or system_temp.startswith(sys_dir + "/")):
            continue
        if resolved_lower == sys_dir or resolved_lower.startswith(sys_dir + os.sep.lower()):
            what = (
                "Windows system or protected program directories (including AppData)"
                if os.name == "nt"
                else "system, application or library folders"
            )
            raise ValueError(
                f"Scanning {what} is not permitted. "
                "Please choose a personal folder such as Downloads, Documents, or Desktop."
            )

    return resolved


def scan_folder(
    folder_path: str,
    include_subfolders: bool = True,
    detect_duplicates: bool = True,
    generate_plan: bool = True,
    recent_buffer_seconds: Optional[float] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> ScanResponse:
    """
    Performs a safe, read-only scan of the specified folder.
    Evaluates each file independently for scanning, classification, normal organization
    eligibility, and duplicate detection participation.
    Supports live progress reporting via `progress_callback`.
    """
    if recent_buffer_seconds is None:
        recent_buffer_seconds = get_recent_file_buffer_seconds()

    target_dir = validate_folder_path(folder_path)
    root_str = str(target_dir)

    if progress_callback:
        progress_callback({
            "phase": "traversing",
            "phase_label": "Scanning directories & collecting metadata...",
            "files_discovered": 0,
            "folders_discovered": 0,
            "skipped_items": 0,
        })

    total_files = 0
    total_folders = 0
    total_size_bytes = 0
    skipped_items = 0
    skipped_protected_empty = 0

    category_counts: Dict[str, int] = {cat: 0 for cat in ALL_CATEGORIES}
    category_sizes: Dict[str, int] = {cat: 0 for cat in ALL_CATEGORIES}
    scanned_files: List[ScannedFile] = []
    empty_files_list: List[EmptyFileItem] = []

    # Traverse root (and subfolders when include_subfolders=True) safely using
    # iterative os.scandir without following symlinks or junctions.
    # On Windows, os.scandir entry.stat() uses cached WIN32_FIND_DATAW avoiding extra syscalls.
    try:
        root_mtime = os.stat(root_str, follow_symlinks=False).st_mtime
    except OSError:
        root_mtime = None

    dirs_to_visit = [(root_str, None, 0, root_mtime, False)]
    first_dir = True
    visited_dirs: Set[str] = set()
    dir_meta: Dict[str, Dict] = {}

    # Directories to skip traversing into for safety and performance
    dir_skip_names = {
        "$recycle.bin",
        "system volume information",
        "recovery",
        "windows.old",
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
    }

    try:
        central_duplicates_norm = os.path.normcase(os.path.abspath(get_central_duplicates_dir()))
    except Exception:
        central_duplicates_norm = None

    try:
        empty_section_norm = os.path.normcase(os.path.abspath(get_empty_section_dir()))
    except Exception:
        empty_section_norm = None

    while dirs_to_visit:
        current_dir, parent_norm, depth, current_mtime, in_app_dir = dirs_to_visit.pop()
        # Cycle protection against directory junctions or recursive links
        norm_dir = os.path.normcase(os.path.abspath(current_dir))
        if norm_dir in visited_dirs:
            continue
        visited_dirs.add(norm_dir)
        dir_meta[norm_dir] = {
            "path": current_dir,
            "parent": parent_norm,
            "depth": depth,
            "mtime": current_mtime,
            "has_non_empty_or_blocked": False,
            "children": [],
        }

        try:
            with os.scandir(current_dir) as entries:
                raw_entries = list(entries)

            # Detect installed application directory signature once per subdirectory
            if depth > 0 and not in_app_dir and raw_entries:
                child_file_names = []
                child_dir_names = []
                for re_entry in raw_entries:
                    try:
                        if re_entry.is_dir(follow_symlinks=False):
                            child_dir_names.append(re_entry.name)
                        elif re_entry.is_file(follow_symlinks=False):
                            child_file_names.append(re_entry.name)
                    except OSError:
                        pass
                if is_installed_app_directory_signature(
                    os.path.basename(current_dir), child_file_names, child_dir_names
                ):
                    in_app_dir = True

            for entry in raw_entries:
                # Prune quarantine directory, central Desktop\Duplicates, and independent Desktop\Empty Section
                if entry.name.lower().startswith(".taskpilot_quarantine"):
                    dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                    skipped_protected_empty += 1
                    continue
                entry_abs_norm = os.path.normcase(os.path.abspath(entry.path))
                if (central_duplicates_norm and entry_abs_norm == central_duplicates_norm) or (
                    empty_section_norm and entry_abs_norm == empty_section_norm
                ):
                    dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                    skipped_protected_empty += 1
                    continue

                try:
                    # Reject symlinks immediately
                    if entry.is_symlink():
                        skipped_items += 1
                        skipped_protected_empty += 1
                        dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                        continue

                    # On Windows, directory junctions and reparse points are not considered symlinks
                    # by is_symlink(), but report FILE_ATTRIBUTE_REPARSE_POINT (0x0400) or non-zero st_reparse_tag
                    stat_res = entry.stat(follow_symlinks=False)
                    is_reparse = getattr(stat_res, "st_reparse_tag", 0) != 0 or bool(
                        getattr(stat_res, "st_file_attributes", 0) & 0x0400
                    )
                    if is_reparse:
                        skipped_items += 1
                        skipped_protected_empty += 1
                        dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                        continue

                    if entry.is_dir(follow_symlinks=False):
                        if include_subfolders:
                            if (
                                entry.name.lower() in dir_skip_names
                                or is_windows_reserved_name(entry.name)
                                or has_trailing_dots_or_spaces(entry.name)
                            ):
                                dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                                skipped_protected_empty += 1
                                continue
                            total_folders += 1
                            child_norm = os.path.normcase(os.path.abspath(entry.path))
                            dir_meta[norm_dir]["children"].append(child_norm)
                            dirs_to_visit.append((entry.path, norm_dir, depth + 1, stat_res.st_mtime, in_app_dir))
                        else:
                            total_folders += 1
                            dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                    elif entry.is_file(follow_symlinks=False):
                        # Any file inside this directory means the directory itself is NOT empty
                        dir_meta[norm_dir]["has_non_empty_or_blocked"] = True

                        # Exclude active browser downloads, temp files, system/shell files, and reserved names
                        if (
                            is_unsafe_or_system_file(entry.name)
                            or is_windows_reserved_name(entry.name)
                            or has_trailing_dots_or_spaces(entry.name)
                        ):
                            skipped_items += 1
                            skipped_protected_empty += 1
                            continue

                        # Exclude files modified within the safety buffer (default: 60s)
                        if is_file_modified_recently(stat_res, buffer_seconds=recent_buffer_seconds):
                            skipped_items += 1
                            skipped_protected_empty += 1
                            continue

                        size = stat_res.st_size
                        mtime_dt = datetime.fromtimestamp(stat_res.st_mtime, tz=timezone.utc)
                        ext = os.path.splitext(entry.name)[1].lower()
                        category = classify_file_extension(ext)
                        can_org, org_reason, excl_cat = evaluate_organization_eligibility(
                            entry.name, ext, in_installed_app_dir=in_app_dir
                        )

                        can_dup = size > 0
                        dup_reason = "Zero-byte file is reviewed in Empty Section rather than SHA-256 duplicates." if size <= 0 else None

                        scanned_files.append(
                            ScannedFile(
                                name=entry.name,
                                path=entry.path,
                                extension=ext,
                                size_bytes=size,
                                size_formatted=format_size(size),
                                modified_date=mtime_dt.isoformat(),
                                category=category,
                                can_organize=can_org,
                                organization_exclusion_reason=org_reason,
                                exclusion_category=excl_cat,
                                can_detect_duplicates=can_dup,
                                duplicate_exclusion_reason=dup_reason,
                            )
                        )

                        if size == 0 and not in_app_dir:
                            empty_files_list.append(
                                EmptyFileItem(
                                    name=entry.name,
                                    path=entry.path,
                                    relative_path=os.path.relpath(entry.path, root_str),
                                    extension=ext,
                                    size_bytes=0,
                                    size_formatted="0 B",
                                    modified_date=mtime_dt.isoformat(),
                                    category=category,
                                )
                            )

                        total_files += 1
                        total_size_bytes += size
                        category_counts[category] = category_counts.get(category, 0) + 1
                        category_sizes[category] = category_sizes.get(category, 0) + size

                        if progress_callback and total_files % 500 == 0:
                            progress_callback({
                                "phase": "traversing",
                                "phase_label": f"Scanning folders ({total_files:,} files discovered)...",
                                "files_discovered": total_files,
                                "folders_discovered": total_folders,
                                "skipped_items": skipped_items,
                            })

                except (PermissionError, FileNotFoundError, OSError):
                    skipped_items += 1
                    skipped_protected_empty += 1
                    dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
                    continue
        except (PermissionError, OSError) as dir_err:
            if first_dir:
                raise ValueError(f"Unable to access the selected folder: {str(dir_err)}")
            skipped_items += 1
            skipped_protected_empty += 1
            dir_meta[norm_dir]["has_non_empty_or_blocked"] = True
            continue
        finally:
            first_dir = False

    # Evaluate directory emptiness bottom-up (deepest first); root (depth == 0) is never eligible
    empty_folders_list: List[EmptyFolderItem] = []
    if include_subfolders:
        is_empty_dir_map: Dict[str, bool] = {}
        subtree_empty_counts: Dict[str, int] = {}
        for d_norm in sorted(dir_meta.keys(), key=lambda k: dir_meta[k]["depth"], reverse=True):
            meta = dir_meta[d_norm]
            if meta["depth"] == 0:
                is_empty_dir_map[d_norm] = False
                continue
            if meta["has_non_empty_or_blocked"]:
                is_empty_dir_map[d_norm] = False
            else:
                children = meta["children"]
                all_children_empty = all(is_empty_dir_map.get(c, False) for c in children)
                is_empty_dir_map[d_norm] = all_children_empty
                if all_children_empty:
                    sub_cnt = sum(1 + subtree_empty_counts.get(c, 0) for c in children)
                    subtree_empty_counts[d_norm] = sub_cnt
                    mtime_iso = (
                        datetime.fromtimestamp(meta["mtime"], tz=timezone.utc).isoformat()
                        if meta["mtime"] is not None
                        else datetime.now(timezone.utc).isoformat()
                    )
                    empty_folders_list.append(
                        EmptyFolderItem(
                            name=os.path.basename(meta["path"]),
                            path=meta["path"],
                            relative_path=os.path.relpath(meta["path"], root_str),
                            modified_date=mtime_iso,
                            nesting_depth=meta["depth"],
                            is_nested_parent=bool(children),
                            empty_subfolder_count=sub_cnt,
                        )
                    )

    empty_files_list.sort(key=lambda item: item.relative_path.lower())
    empty_folders_list.sort(key=lambda item: item.relative_path.lower())

    try:
        empty_section_path = get_empty_section_dir()
        empty_files_dir = get_empty_files_dir()
        empty_folders_dir = get_empty_folders_dir()
    except Exception:
        empty_section_path = None
        empty_files_dir = None
        empty_folders_dir = None

    empty_summary = EmptySummary(
        total_empty_files=len(empty_files_list),
        total_empty_folders=len(empty_folders_list),
        empty_section_path=empty_section_path,
        empty_files_dir=empty_files_dir,
        empty_folders_dir=empty_folders_dir,
        skipped_protected_count=skipped_protected_empty,
        empty_files=empty_files_list,
        empty_folders=empty_folders_list,
    )

    # Sort files by name for consistent display
    scanned_files.sort(key=lambda f: f.name.lower())

    # Build category breakdown list (only include non-zero or sort by count descending)
    category_summaries: List[CategorySummary] = []
    for cat in sorted(ALL_CATEGORIES, key=lambda c: (category_counts.get(c, 0), category_sizes.get(c, 0)), reverse=True):
        count = category_counts.get(cat, 0)
        size = category_sizes.get(cat, 0)
        category_summaries.append(
            CategorySummary(
                category=cat,
                count=count,
                total_size_bytes=size,
                total_size_formatted=format_size(size),
            )
        )

    summary = ScanSummary(
        total_files=total_files,
        total_folders=total_folders,
        total_size_bytes=total_size_bytes,
        total_size_formatted=format_size(total_size_bytes),
        categories=category_summaries,
    )

    # Phase 2: Compute duplicate groups and organization preview independently
    if progress_callback:
        progress_callback({
            "phase": "hashing_duplicates",
            "phase_label": f"Checking {total_files:,} files for content duplicates...",
            "files_discovered": total_files,
            "folders_discovered": total_folders,
            "skipped_items": skipped_items,
        })

    duplicates = (
        find_duplicates(scanned_files, root_str, progress_callback=progress_callback)
        if detect_duplicates
        else None
    )

    if progress_callback:
        progress_callback({
            "phase": "planning",
            "phase_label": "Building safe organization & eligibility plan...",
            "files_discovered": total_files,
            "folders_discovered": total_folders,
            "skipped_items": skipped_items,
        })

    organization_plan = generate_organization_plan(scanned_files, root_str) if generate_plan else None

    return ScanResponse(
        folder_path=str(target_dir),
        folder_name=target_dir.name or str(target_dir),
        summary=summary,
        files=scanned_files,
        duplicates=duplicates,
        empty_items=empty_summary,
        organization_plan=organization_plan,
        skipped_items=skipped_items,
        message=f"Scanned {total_files} files across {total_folders} folders.",
    )
