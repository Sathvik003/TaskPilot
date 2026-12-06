"""
Safety & Path Validation Utilities for TaskPilot File Converter
---------------------------------------------------------------
Enforces non-destructive conversion invariants:
- Rejects symlinks, Windows junctions, UNC paths, ADS streams, device paths, and system directories.
- Strictly blocks writing outputs inside Desktop\\Duplicates, Desktop\\Empty Section,
  .TaskPilot_Quarantine, or existing organization category folders.
- Stages outputs via temporary files and finalizes atomically without overwriting existing files.
"""

import os
import re
import uuid
from pathlib import Path
from typing import Optional, Set

from organizer.utils import (
    DestinationCollisionError,
    format_size,
    get_central_duplicates_dir,
    get_empty_section_dir,
    has_alternate_data_stream,
    has_trailing_dots_or_spaces,
    is_device_or_unsafe_path,
    is_path_safe_under_root,
    is_symlink_or_junction,
    is_unc_path,
    is_unsafe_or_system_file,
    is_windows_reserved_name,
    resolve_windows_desktop_path,
    DISALLOWED_CATEGORY_FOLDERS,
)

MAX_CONVERSION_FILE_BYTES = 500 * 1024 * 1024  # 500 MB safety ceiling per input file
EXECUTABLE_AND_SCRIPT_EXTS: Set[str] = {
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".scr", ".com", ".dll", ".sys", ".lnk"
}


def get_default_converted_dir(desktop_override: Optional[str] = None) -> str:
    """
    Resolves `<Resolved Windows Desktop>\\TaskPilot Converted` without creating it prematurely.
    Validates that any existing target is a genuine real directory.
    """
    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_override)
    target = os.path.normpath(os.path.join(str(desktop_dir), "TaskPilot Converted"))
    if os.path.exists(target):
        if is_symlink_or_junction(target, strict_reparse=True):
            raise ValueError(f"Security violation: '{target}' cannot be a symlink or junction.")
        if not os.path.isdir(target):
            raise ValueError(f"Destination conflict: '{target}' exists as a file instead of a folder.")
    return target


def _is_forbidden_system_path(norm_path: str) -> bool:
    lower = norm_path.lower()
    p = Path(norm_path)
    if str(p) == p.anchor or lower.rstrip("\\/") == p.anchor.lower().rstrip("\\/"):
        return True
    for env_key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        val = os.environ.get(env_key)
        if val:
            try:
                resolved = str(Path(val).resolve()).lower()
                if lower == resolved or lower.startswith(resolved + os.sep.lower()):
                    return True
            except Exception:
                pass
    return False


def validate_conversion_source_file(raw_path: str) -> str:
    """
    Validates that `raw_path` points to a readable, regular, non-symlink, non-system file
    within size limits. Returns the normalized resolved path or raises ValueError.
    """
    if not raw_path or not isinstance(raw_path, str):
        raise ValueError("Source file path cannot be empty.")

    cleaned = raw_path.strip().strip('"').strip("'").strip()
    if not cleaned:
        raise ValueError("Source file path cannot be empty.")

    if is_device_or_unsafe_path(cleaned) or has_alternate_data_stream(cleaned) or is_unc_path(cleaned):
        raise ValueError("Unsafe path syntax (network/UNC, device, or ADS stream) is not supported.")

    base = os.path.basename(cleaned)
    if is_windows_reserved_name(base) or has_trailing_dots_or_spaces(base):
        raise ValueError("Filenames with Windows reserved device names or trailing dots/spaces are rejected.")

    if is_unsafe_or_system_file(cleaned):
        raise ValueError("System metadata, lock files, and temporary download files cannot be converted.")

    ext = os.path.splitext(base)[1].lower()
    if ext in EXECUTABLE_AND_SCRIPT_EXTS:
        raise ValueError(f"Executable or script files ({ext}) cannot be converted for safety.")

    if not os.path.exists(cleaned):
        raise ValueError("Source file no longer exists on disk.")

    if is_symlink_or_junction(cleaned, strict_reparse=True):
        raise ValueError("Symbolic links and Windows junctions are not permitted.")

    try:
        resolved = str(Path(cleaned).resolve())
    except Exception as exc:
        raise ValueError(f"Invalid file path: {exc}") from exc

    if is_symlink_or_junction(resolved, strict_reparse=True):
        raise ValueError("Resolved path traverses a symbolic link or junction.")

    if not os.path.isfile(resolved):
        raise ValueError("Selected source path is not a regular file.")

    if _is_forbidden_system_path(resolved):
        raise ValueError("Windows system directories are protected and cannot be used.")

    size_bytes = os.stat(resolved, follow_symlinks=False).st_size
    if size_bytes <= 0:
        raise ValueError("Zero-byte files cannot be converted.")
    if size_bytes > MAX_CONVERSION_FILE_BYTES:
        raise ValueError(
            f"File exceeds maximum conversion size limit ({format_size(MAX_CONVERSION_FILE_BYTES)})."
        )

    return resolved


def validate_conversion_destination_dir(
    raw_dest: Optional[str] = None,
    desktop_override: Optional[str] = None,
) -> str:
    """
    Validates the output folder for converted files.
    Rejects Desktop\\Duplicates, Desktop\\Empty Section, quarantine directories,
    existing organization category folders, system folders, and symlinks/junctions.
    """
    if raw_dest is None or not raw_dest.strip():
        dest = get_default_converted_dir(desktop_override=desktop_override)
    else:
        cleaned = raw_dest.strip().strip('"').strip("'").strip()
        if is_device_or_unsafe_path(cleaned) or has_alternate_data_stream(cleaned) or is_unc_path(cleaned):
            raise ValueError("Unsafe destination path syntax is not allowed.")
        try:
            dest = str(Path(cleaned).resolve())
        except Exception as exc:
            raise ValueError(f"Invalid destination directory: {exc}") from exc

    if _is_forbidden_system_path(dest):
        raise ValueError("System folders or drive roots cannot be used as a conversion destination.")

    if os.path.exists(dest):
        if is_symlink_or_junction(dest, strict_reparse=True):
            raise ValueError("Destination folder cannot be a symbolic link or junction.")
        if not os.path.isdir(dest):
            raise ValueError("Destination path already exists as a file, not a directory.")

    # Strictly forbid writing inside TaskPilot organization/quarantine/review folders
    try:
        dups_dir = get_central_duplicates_dir(desktop_override=desktop_override)
        if is_path_safe_under_root(dups_dir, dest):
            raise ValueError("Converted files cannot be placed inside Desktop\\Duplicates.")
    except ValueError as err:
        if "Converted files cannot be placed" in str(err):
            raise

    try:
        empty_dir = get_empty_section_dir(desktop_override=desktop_override)
        if is_path_safe_under_root(empty_dir, dest):
            raise ValueError("Converted files cannot be placed inside Desktop\\Empty Section.")
    except ValueError as err:
        if "Converted files cannot be placed" in str(err):
            raise

    parts_lower = [part.lower() for part in Path(dest).parts]
    if any(part.startswith(".taskpilot_quarantine") for part in parts_lower):
        raise ValueError("Converted files cannot be placed inside a quarantine directory.")

    leaf_name = os.path.basename(dest).lower()
    if leaf_name in DISALLOWED_CATEGORY_FOLDERS:
        raise ValueError(
            f"Destination folder name '{os.path.basename(dest)}' conflicts with an organization category folder. Please choose another location."
        )

    return os.path.normpath(dest)


def allocate_collision_safe_output_path(
    dest_dir: str,
    desired_stem: str,
    target_ext: str,
    reserved_paths_lower: Optional[Set[str]] = None,
) -> str:
    """
    Computes a unique, non-overwriting output file path inside `dest_dir`
    (e.g., `photo.png`, `photo (1).png`, `photo (2).png`).
    """
    safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", desired_stem or "converted").strip(" .")
    if not safe_stem or is_windows_reserved_name(safe_stem):
        safe_stem = f"{safe_stem or 'converted'}_file"

    ext = target_ext if target_ext.startswith(".") else f".{target_ext}"
    ext = ext.lower()

    existing_lower: Set[str] = set()
    if os.path.isdir(dest_dir):
        try:
            with os.scandir(dest_dir) as entries:
                for entry in entries:
                    existing_lower.add(entry.name.lower())
        except OSError:
            pass

    reserved = reserved_paths_lower if reserved_paths_lower is not None else set()

    candidate_name = f"{safe_stem}{ext}"
    candidate_path = os.path.normpath(os.path.join(dest_dir, candidate_name))
    counter = 1
    while (
        candidate_name.lower() in existing_lower
        or candidate_path.lower() in reserved
        or os.path.exists(candidate_path)
    ):
        candidate_name = f"{safe_stem} ({counter}){ext}"
        candidate_path = os.path.normpath(os.path.join(dest_dir, candidate_name))
        counter += 1

    reserved.add(candidate_path.lower())
    return candidate_path


def make_temp_output_path(dest_dir: str, target_ext: str) -> str:
    ext = target_ext if target_ext.startswith(".") else f".{target_ext}"
    return os.path.join(dest_dir, f".taskpilot_conv_tmp_{uuid.uuid4().hex[:10]}{ext.lower()}")


def finalize_temp_output_no_overwrite(
    temp_path: str,
    dest_dir: str,
    desired_stem: str,
    target_ext: str,
    reserved_paths_lower: Optional[Set[str]] = None,
) -> str:
    """
    Atomically renames `temp_path` to a verified collision-free destination without overwriting.
    Retries on race-condition FileExistsError by allocating the next sequential filename.
    """
    if not os.path.isfile(temp_path) or os.path.getsize(temp_path) <= 0:
        raise OSError("Conversion produced no valid output file.")

    for _ in range(50):
        dest_path = allocate_collision_safe_output_path(
            dest_dir=dest_dir,
            desired_stem=desired_stem,
            target_ext=target_ext,
            reserved_paths_lower=reserved_paths_lower,
        )
        try:
            if os.name == "nt":
                os.rename(temp_path, dest_path)
            else:
                os.link(temp_path, dest_path)
                os.unlink(temp_path)
            return dest_path
        except FileExistsError:
            continue
        except OSError as exc:
            if getattr(exc, "winerror", None) == 183:
                continue
            raise

    raise DestinationCollisionError("Unable to allocate a unique collision-free output path.")
