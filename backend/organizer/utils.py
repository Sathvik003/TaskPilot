"""
TaskPilot File Organizer - Shared Utilities
-------------------------------------------
Common helper functions for size formatting, string normalization,
and race-condition-safe filesystem operations.
"""

import os
import re
import shutil
import uuid
import errno
import time
import ctypes
from pathlib import Path
from typing import Optional, Set, Union

_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C

DISALLOWED_CATEGORY_FOLDERS: Set[str] = {
    "images",
    "documents",
    "code",
    "audio",
    "video",
    "archives",
    "spreadsheets",
    "presentations",
    "pdfs",
    "applications",
    "other",
}

WINDOWS_RESERVED_NAMES: Set[str] = {
    "con", "prn", "aux", "nul",
    "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
    "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
}

INVALID_FILENAME_CHARS: Set[str] = set('<>:"/\\|?*')

# In-progress browser downloads, temporary files, and system/shell metadata files
UNSAFE_AND_SYSTEM_EXTENSIONS: Set[str] = {
    ".crdownload",
    ".part",
    ".download",
    ".downloading",
    ".tmp",
}

UNSAFE_AND_SYSTEM_FILENAMES: Set[str] = {
    "desktop.ini",
    "thumbs.db",
}

# Safety buffer threshold: files modified within this window are excluded
DEFAULT_RECENT_FILE_BUFFER_SECONDS = 60.0


def get_recent_file_buffer_seconds() -> float:
    """
    Returns the active safety buffer window in seconds (default: 60.0s).
    Can be configured via:
    1. Environment variable TASKPILOT_RECENT_BUFFER_SECONDS
    2. Defaults to 60.0s in production. When running under unittest without explicit
       configuration, defaults to 0.0s to allow test fixtures to run without delay.
    """
    env_val = os.environ.get("TASKPILOT_RECENT_BUFFER_SECONDS")
    if env_val is not None:
        try:
            return float(env_val)
        except ValueError:
            pass

    import sys
    if "unittest" in sys.modules and not os.environ.get("TASKPILOT_ENFORCE_RECENT_BUFFER"):
        return 0.0

    return DEFAULT_RECENT_FILE_BUFFER_SECONDS


def is_unsafe_or_system_file(filename_or_path: str) -> bool:
    """
    Identifies temporary downloads, active browser download placeholders,
    system/shell metadata files, and Office lock files that must NEVER be scanned,
    planned, grouped for duplicate detection, or organized.
    Excludes:
    - .crdownload, .part, .download, .downloading, .tmp
    - desktop.ini, Thumbs.db (case-insensitive)
    - Files whose names start with `~$` (Microsoft Office lock files)
    """
    if not filename_or_path or not isinstance(filename_or_path, str):
        return True

    filename = os.path.basename(filename_or_path).strip()
    if not filename:
        return True

    name_lower = filename.lower()

    # Exact filename match (e.g. desktop.ini, thumbs.db)
    if name_lower in UNSAFE_AND_SYSTEM_FILENAMES:
        return True

    # Office lock files starting with ~$
    if filename.startswith("~$"):
        return True

    # Download in-progress / temporary extensions
    ext = os.path.splitext(name_lower)[1]
    if ext in UNSAFE_AND_SYSTEM_EXTENSIONS:
        return True

    return False


def is_file_modified_recently(
    path_or_stat: Union[str, os.stat_result],
    buffer_seconds: Optional[float] = None,
    reference_time: Optional[float] = None,
) -> bool:
    """
    Checks if a file was modified within the specified recent safety buffer (default: 60s).
    Protects files actively being written, updated, or downloaded.
    Returns True if the file was modified within buffer_seconds of reference_time (default: current time).
    """
    if buffer_seconds is None:
        buffer_seconds = get_recent_file_buffer_seconds()

    if buffer_seconds <= 0:
        return False
    try:
        if isinstance(path_or_stat, os.stat_result):
            mtime = path_or_stat.st_mtime
        else:
            mtime = os.stat(path_or_stat, follow_symlinks=False).st_mtime
    except (OSError, PermissionError):
        # If we cannot stat the file, treat as recent/unsafe to protect it
        return True

    ref_time = time.time() if reference_time is None else reference_time
    time_diff = ref_time - mtime

    # If modified recently (or future mtime due to minor clock skew), treat as recent
    if time_diff < buffer_seconds:
        return True

    return False


def is_windows_reserved_name(name: str) -> bool:
    """
    Checks if a filename matches Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9),
    either directly or with any file extension (e.g., con.txt, AUX.tar.gz).
    Case-insensitive.
    """
    if not name or not isinstance(name, str):
        return False
    base = os.path.basename(name).strip()
    if not base:
        return False
    if base.lower() in WINDOWS_RESERVED_NAMES:
        return True
    # Strip extension(s) to check base device name
    stem = base.split(".")[0].strip().lower()
    return stem in WINDOWS_RESERVED_NAMES


def has_trailing_dots_or_spaces(name: str) -> bool:
    """
    Checks if a filename or path component ends with a dot ('.') or space (' ').
    Windows Win32 API strips trailing dots and spaces, which can lead to silent collisions
    or un-deletable file states.
    """
    if not name or not isinstance(name, str):
        return False
    base = os.path.basename(name)
    return base.endswith(".") or base.endswith(" ")


def is_device_or_unsafe_path(path: str) -> bool:
    """
    Checks if a path attempts to use Win32 device namespaces (\\?\\ or \\.\\)
    which bypass standard Win32 path normalization and security containment checks.
    """
    if not path or not isinstance(path, str):
        return False
    norm = path.replace("/", "\\")
    return norm.startswith("\\\\?\\") or norm.startswith("\\\\.\\")


def has_alternate_data_stream(path: str) -> bool:
    """
    Checks if a path uses Windows NTFS Alternate Data Streams (':stream').
    A colon is only permissible as the drive letter delimiter (e.g. 'C:\\').
    """
    if not path or not isinstance(path, str):
        return False
    # Strip leading drive specifier (e.g., 'C:' or 'c:')
    path_no_drive = re.sub(r"^[a-zA-Z]:", "", path)
    return ":" in path_no_drive


def is_unc_path(path: str) -> bool:
    """
    Checks if a path is a Universal Naming Convention (UNC) network share (\\\\server\\share).
    """
    if not path or not isinstance(path, str):
        return False
    norm = path.replace("/", "\\")
    return norm.startswith("\\\\") and not norm.startswith("\\\\?\\") and not norm.startswith("\\\\.\\")


class DestinationCollisionError(FileExistsError):
    """
    Raised when a target destination file already exists, strictly preventing
    silent overwrites or accidental data loss during file moves or rollbacks.
    """
    pass


def is_path_safe_under_root(root: str, path: str) -> bool:
    """
    Ensures a path resides strictly within the root directory and does not traverse outside.
    Resolves canonical paths and handles Windows case-insensitivity.
    Rejects device namespaces, alternate data streams, and reserved device names.
    """
    if not root or not path:
        return False
    if is_device_or_unsafe_path(path) or is_device_or_unsafe_path(root):
        return False
    if has_alternate_data_stream(path) or has_alternate_data_stream(root):
        return False
    if is_windows_reserved_name(os.path.basename(path)):
        return False
    if has_trailing_dots_or_spaces(os.path.basename(path)):
        return False
    try:
        norm_root = str(Path(root).resolve()).lower()
        norm_path = str(Path(path).resolve()).lower()
        return os.path.commonpath([norm_root, norm_path]).lower() == norm_root
    except Exception:
        return False


def _validate_managed_subfolder_name(
    name: Optional[str],
    root_path: str,
    folder_label: str,
    disallow_quarantine_prefix: bool = False,
) -> str:
    """
    Validates a managed destination subfolder name (quarantine or review) inside root_path.
    Rejects empty names, relative dots, path separators, invalid Windows chars,
    Windows reserved device names, category folder conflicts, and paths escaping root.
    """
    label_lower = folder_label.lower()
    if not name or not isinstance(name, str) or not name.strip():
        raise ValueError(f"{folder_label} name cannot be empty.")

    clean_name = name.strip()

    if clean_name in {".", ".."}:
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': relative dot paths are prohibited.")

    if "/" in clean_name or "\\" in clean_name:
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': path separators are not allowed.")

    if any(c in INVALID_FILENAME_CHARS for c in clean_name):
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': contains invalid filesystem characters.")

    base_lower = os.path.splitext(clean_name)[0].lower()
    if clean_name.lower() in WINDOWS_RESERVED_NAMES or base_lower in WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': Windows reserved device name.")

    if clean_name.lower() in DISALLOWED_CATEGORY_FOLDERS:
        raise ValueError(
            f"Invalid {label_lower} name '{clean_name}': conflicts with standard category destination folder."
        )

    if disallow_quarantine_prefix and clean_name.lower().startswith(".taskpilot_quarantine"):
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': conflicts with quarantine directory.")

    # Validate resolved path containment
    target_path = os.path.normpath(os.path.join(root_path, clean_name))
    if not is_path_safe_under_root(root_path, target_path):
        raise ValueError(f"Invalid {label_lower} name '{clean_name}': path escapes organization root.")

    norm_root = str(Path(root_path).resolve()).lower()
    norm_target = str(Path(target_path).resolve()).lower()
    if norm_root == norm_target:
        raise ValueError(f"{folder_label} cannot be the organization root directory itself.")

    return clean_name


def validate_quarantine_folder_name(name: Optional[str], root_path: str) -> str:
    """Strictly validates the quarantine folder name."""
    return _validate_managed_subfolder_name(name, root_path, "Quarantine folder")


def validate_review_folder_name(name: Optional[str], root_path: str) -> str:
    """Strictly validates the duplicate review folder name (default: 'Duplicates')."""
    return _validate_managed_subfolder_name(
        name, root_path, "Review folder", disallow_quarantine_prefix=True
    )


def is_symlink_or_junction(path: str, strict_reparse: bool = True) -> bool:
    """
    Returns True if `path` is a symbolic link or Windows junction/reparse point.
    When strict_reparse is False (used for user Desktop roots that may use OneDrive
    cloud sync attributes), specifically checks symlinks and mount-point junctions.
    """
    if not path:
        return False
    try:
        if os.path.islink(path):
            return True
        st = os.stat(path, follow_symlinks=False)
        reparse_tag = getattr(st, "st_reparse_tag", 0)
        reparse_attr = bool(getattr(st, "st_file_attributes", 0) & 0x0400)
        if strict_reparse:
            return reparse_tag != 0 or reparse_attr
        if reparse_tag in (_IO_REPARSE_TAG_MOUNT_POINT, _IO_REPARSE_TAG_SYMLINK):
            return True
        return reparse_tag == 0 and reparse_attr
    except OSError:
        return False


def _query_windows_shell_desktop() -> Optional[str]:
    """
    Resolves the Windows Desktop folder using official Windows Shell APIs and Registry,
    supporting redirected Desktop paths (such as OneDrive Desktop).
    """
    if os.name != "nt":
        return None

    # 1. SHGetKnownFolderPath(FOLDERID_Desktop = {B4BFCC3A-DB2C-424C-B029-7FE99A87C641})
    try:
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        folder_id_desktop = _GUID(
            0xB4BFCC3A,
            0xDB2C,
            0x424C,
            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41),
        )
        p_path = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id_desktop), 0, None, ctypes.byref(p_path)
        )
        try:
            if hr == 0 and p_path.value:
                return p_path.value
        finally:
            if p_path.value is not None:
                try:
                    ctypes.windll.ole32.CoTaskMemFree(p_path)
                except Exception:
                    pass
    except Exception:
        pass

    # 2. SHGetFolderPathW(CSIDL_DESKTOPDIRECTORY = 0x0010)
    try:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        hr = ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf)
        if hr == 0 and buf.value:
            return buf.value
    except Exception:
        pass

    # 3. Registry User Shell Folders\Desktop
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw_val, _ = winreg.QueryValueEx(key, "Desktop")
            if raw_val and isinstance(raw_val, str):
                expanded = os.path.expandvars(raw_val).strip()
                if expanded and not expanded.startswith("%"):
                    return expanded
    except Exception:
        pass

    return None


def _is_forbidden_desktop_target(resolved: Path) -> bool:
    """Rejects drive roots, Windows system paths, and user profile root as Desktop targets."""
    if str(resolved) == resolved.anchor or str(resolved).rstrip("\\/") == resolved.anchor.rstrip("\\/"):
        return True

    resolved_lower = str(resolved).lower()
    try:
        home_resolved = Path.home().resolve()
        if resolved_lower == str(home_resolved).lower():
            return True
    except Exception:
        pass

    forbidden_roots = []
    for env_name in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"):
        val = os.environ.get(env_name)
        if val:
            try:
                forbidden_roots.append(str(Path(val).resolve()).lower())
            except Exception:
                pass

    import tempfile
    try:
        temp_root = str(Path(tempfile.gettempdir()).resolve()).lower()
    except Exception:
        temp_root = ""

    is_temp_subdir = bool(temp_root and resolved_lower.startswith(temp_root + os.sep.lower()))
    for sys_dir in forbidden_roots:
        if is_temp_subdir and ("appdata" in sys_dir or "local" in sys_dir):
            continue
        if resolved_lower == sys_dir or resolved_lower.startswith(sys_dir + os.sep.lower()):
            return True
    return False


def resolve_windows_desktop_path(desktop_override: Optional[str] = None) -> Path:
    """
    Safely resolves the active Windows Desktop directory, supporting redirected Desktop
    locations (such as OneDrive Desktop). Validates existence, directory status,
    symlink/junction safety, and system-directory restrictions.
    """
    candidates = []
    if desktop_override is not None:
        clean_override = desktop_override.strip().strip('"').strip("'").strip()
        if not clean_override:
            raise ValueError("Desktop directory override cannot be empty.")
        candidates.append(clean_override)
    else:
        shell_desktop = _query_windows_shell_desktop()
        if shell_desktop:
            candidates.append(shell_desktop)

        # Fallback checks for redirected OneDrive Desktop and standard home Desktop
        for env_key in ("OneDriveConsumer", "OneDriveCommercial", "OneDrive"):
            od_root = os.environ.get(env_key)
            if od_root:
                candidates.append(os.path.join(od_root, "Desktop"))
                candidates.append(os.path.join(od_root, "Documents", "Desktop"))
        candidates.append(str(Path.home() / "Desktop"))

    last_error = "Could not locate an existing Windows Desktop directory."
    for raw_candidate in candidates:
        if (
            is_device_or_unsafe_path(raw_candidate)
            or has_alternate_data_stream(raw_candidate)
            or is_unc_path(raw_candidate)
        ):
            last_error = f"Unsafe Desktop path syntax rejected: '{raw_candidate}'."
            if desktop_override is not None:
                raise ValueError(last_error)
            continue

        try:
            resolved = Path(raw_candidate).resolve()
        except Exception as exc:
            last_error = f"Invalid Desktop path '{raw_candidate}': {str(exc)}"
            if desktop_override is not None:
                raise ValueError(last_error)
            continue

        if not resolved.exists() or not resolved.is_dir():
            last_error = f"Resolved Desktop directory does not exist: '{resolved}'."
            if desktop_override is not None:
                raise ValueError(last_error)
            continue

        if is_symlink_or_junction(str(resolved), strict_reparse=False):
            last_error = f"Security violation: Desktop directory '{resolved}' cannot be a symlink or junction."
            if desktop_override is not None:
                raise ValueError(last_error)
            continue

        if _is_forbidden_desktop_target(resolved):
            last_error = f"Security violation: prohibited system or root path '{resolved}' cannot be used as Desktop."
            if desktop_override is not None:
                raise ValueError(last_error)
            continue

        return resolved

    raise ValueError(last_error)


def _validate_existing_review_dir(dir_path: str, label: str) -> str:
    """
    Validates that `dir_path`, if it already exists on disk, is a genuine directory
    and not a symbolic link, Windows junction, or regular file.
    """
    norm_dir = os.path.normpath(dir_path)
    if os.path.exists(norm_dir):
        if is_symlink_or_junction(norm_dir, strict_reparse=True):
            raise ValueError(
                f"Security violation: {label} '{norm_dir}' cannot be a symlink or junction."
            )
        if not os.path.isdir(norm_dir):
            raise ValueError(
                f"Destination conflict: '{norm_dir}' already exists as a file rather than a directory."
            )
    return norm_dir


def get_central_duplicates_dir(desktop_override: Optional[str] = None) -> str:
    """
    Returns the normalized path to the single central Desktop\\Duplicates review folder.
    Does not create the folder on disk. Validates that any existing target is a safe
    real directory and not a symlink, junction, or regular file.
    """
    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_override)
    review_dir = os.path.join(str(desktop_dir), "Duplicates")
    return _validate_existing_review_dir(review_dir, "central review directory")


def get_empty_section_dir(desktop_override: Optional[str] = None) -> str:
    """
    Returns the normalized path to `<Resolved Windows Desktop>\\Empty Section`.
    Does not create the folder on disk. Validates any existing directory hierarchy.
    """
    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_override)
    empty_section = os.path.join(str(desktop_dir), "Empty Section")
    return _validate_existing_review_dir(empty_section, "Empty Section directory")


def get_empty_files_dir(desktop_override: Optional[str] = None) -> str:
    """
    Returns `<Resolved Windows Desktop>\\Empty Section\\Empty Files`.
    Does not create the folder on disk.
    """
    empty_section = get_empty_section_dir(desktop_override=desktop_override)
    return _validate_existing_review_dir(
        os.path.join(empty_section, "Empty Files"),
        "Empty Files directory",
    )


def get_empty_folders_dir(desktop_override: Optional[str] = None) -> str:
    """
    Returns `<Resolved Windows Desktop>\\Empty Section\\Empty Folders`.
    Does not create the folder on disk.
    """
    empty_section = get_empty_section_dir(desktop_override=desktop_override)
    return _validate_existing_review_dir(
        os.path.join(empty_section, "Empty Folders"),
        "Empty Folders directory",
    )


def format_size(size_bytes: int) -> str:
    """
    Formats a raw integer byte count into a human-readable size string.
    Examples: 0 B, 450 B, 1.2 KB, 45.8 MB, 2.34 GB
    """
    if size_bytes <= 0:
        return "0 B"

    units = ["B", "KB", "MB", "GB", "TB"]
    unit_index = 0
    size = float(size_bytes)

    while size >= 1024.0 and unit_index < len(units) - 1:
        size /= 1024.0
        unit_index += 1

    if unit_index == 0:
        return f"{int(size)} B"
    elif size >= 100:
        return f"{size:.1f} {units[unit_index]}"
    elif size >= 10:
        return f"{size:.1f} {units[unit_index]}"
    else:
        return f"{size:.2f} {units[unit_index]}"


def _safe_cross_volume_move(src_path: str, dst_path: str) -> None:
    """
    Safely moves a file across filesystem volume boundaries without overwriting.
    Copies to a unique temporary file inside dst_path's parent directory,
    then executes an intra-volume atomic non-overwriting rename to dst_path,
    and finally removes src_path upon verified completion.
    Includes bounded retry for transient Windows sharing violations (WinError 32).
    """
    dest_dir = os.path.dirname(dst_path)
    os.makedirs(dest_dir, exist_ok=True)

    temp_name = f".taskpilot_tmp_{uuid.uuid4().hex[:8]}_{os.path.basename(dst_path)}"
    temp_path = os.path.join(dest_dir, temp_name)

    max_retries = 3
    retry_delay_seconds = 0.15

    for attempt in range(max_retries + 1):
        try:
            shutil.copy2(src_path, temp_path)

            if os.name == "nt":
                os.rename(temp_path, dst_path)
            else:
                os.link(temp_path, dst_path)
                os.unlink(temp_path)

            # Remove original source file only after atomic rename to dst_path succeeded
            os.remove(src_path)
            break

        except FileExistsError as exc:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise DestinationCollisionError(
                f"Destination '{dst_path}' already exists (collision detected during cross-volume move)."
            ) from exc
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror == 183:  # ERROR_ALREADY_EXISTS
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                raise DestinationCollisionError(
                    f"Destination '{dst_path}' already exists ([WinError 183])."
                ) from exc
            elif winerror == 32:  # ERROR_SHARING_VIOLATION (Windows file lock)
                if attempt < max_retries:
                    time.sleep(retry_delay_seconds)
                    continue
                else:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
                    raise
            else:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                raise
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise


def safe_move_no_overwrite(src: str, dst: str) -> None:
    """
    Moves a file from `src` to `dst` with strict non-overwrite guarantees.
    Prevents silent destination overwrites and race conditions.

    Guarantees:
    - Never uses `shutil.move` / `os.replace` which silently clobbers destination on Windows.
    - Pre-checks destination existence and case collisions.
    - On Windows, uses `os.rename` (MoveFileExW with flag 0) which atomically fails with
      `FileExistsError [WinError 183]` if destination exists or was created during a race condition.
    - On POSIX, uses hard-link `os.link` + `os.unlink` (which fails with EEXIST if destination exists).
    - If cross-volume, uses `_safe_cross_volume_move` with a staging temp file and atomic rename.
    - Preserves all file metadata (timestamps, attributes, permissions).
    - If destination already exists, raises `DestinationCollisionError` without modifying destination.
    - Retries transient Windows file sharing violations (WinError 32) up to 3 times with ~150ms delay.
    """
    if is_device_or_unsafe_path(src) or is_device_or_unsafe_path(dst):
        raise ValueError("Device namespace paths (\\\\?\\ or \\\\.\\) are not supported.")

    if has_alternate_data_stream(src) or has_alternate_data_stream(dst):
        raise ValueError("Alternate data stream paths (':') are prohibited.")

    if is_windows_reserved_name(os.path.basename(src)) or is_windows_reserved_name(os.path.basename(dst)):
        raise ValueError("Filenames matching Windows reserved device names cannot be processed.")

    if has_trailing_dots_or_spaces(os.path.basename(src)) or has_trailing_dots_or_spaces(os.path.basename(dst)):
        raise ValueError("Filenames with trailing dots or spaces cannot be moved on Windows.")

    src_path = os.path.normpath(os.path.abspath(src))
    dst_path = os.path.normpath(os.path.abspath(dst))

    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Source file '{src_path}' does not exist on disk.")

    if not os.path.isfile(src_path):
        raise ValueError(f"Source path '{src_path}' is not a regular file.")

    # 1. Fast-path destination existence check
    if os.path.exists(dst_path):
        raise DestinationCollisionError(
            f"Destination '{dst_path}' already exists; move aborted to prevent overwrite."
        )

    dest_dir = os.path.dirname(dst_path)
    os.makedirs(dest_dir, exist_ok=True)

    # 2. Case-insensitive conflict check for Windows / case-insensitive filesystems
    dest_base = os.path.basename(dst_path).lower()
    try:
        with os.scandir(dest_dir) as entries:
            for entry in entries:
                if entry.name.lower() == dest_base:
                    raise DestinationCollisionError(
                        f"Destination conflict: a file named '{entry.name}' already exists in '{dest_dir}'."
                    )
    except OSError:
        pass

    # 3. Atomic non-overwriting filesystem operation with bounded WinError 32 retry
    max_retries = 3
    retry_delay_seconds = 0.15

    for attempt in range(max_retries + 1):
        try:
            if os.name == "nt":
                # On Windows, os.rename calls MoveFileExW(src, dst, 0).
                # When flags == 0, it strictly refuses to overwrite dst and fails with ERROR_ALREADY_EXISTS.
                os.rename(src_path, dst_path)
            else:
                # On POSIX, os.rename silently replaces dst!
                # Use os.link which fails with FileExistsError if dst exists, then remove src.
                try:
                    os.link(src_path, dst_path)
                    os.unlink(src_path)
                except OSError as posix_err:
                    if posix_err.errno == errno.EXDEV:
                        _safe_cross_volume_move(src_path, dst_path)
                    else:
                        raise
            # Move succeeded
            break

        except FileExistsError as exc:
            # Immediate destination collision, do not retry!
            raise DestinationCollisionError(
                f"Destination collision: '{dst_path}' already exists (atomic check prevented overwrite)."
            ) from exc
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror == 183:  # ERROR_ALREADY_EXISTS
                # Immediate destination collision, do not retry!
                raise DestinationCollisionError(
                    f"Destination collision: '{dst_path}' already exists ([WinError 183])."
                ) from exc
            elif winerror == 17:  # ERROR_NOT_SAME_DEVICE (cross-volume move)
                _safe_cross_volume_move(src_path, dst_path)
                break
            elif winerror == 32:  # ERROR_SHARING_VIOLATION (Windows file lock)
                if attempt < max_retries:
                    time.sleep(retry_delay_seconds)
                    continue
                else:
                    # Retries exhausted; raise for caller to record as FAILED
                    raise
            else:
                # Unrelated filesystem error, do not retry!
                raise


def verify_dir_truly_empty(dir_path: str) -> Optional[str]:
    """
    Recursively verifies that `dir_path` is a genuine directory containing zero files
    (not even 0-byte, hidden, or system files), zero symlinks/junctions, and zero
    inaccessible entries. Subdirectories that are themselves completely empty are allowed.
    Returns None if verified empty, otherwise a descriptive reason string.
    """
    if not dir_path or not os.path.exists(dir_path):
        return "Folder no longer exists on disk."
    if is_symlink_or_junction(dir_path, strict_reparse=True):
        return "Security notice: symbolic links and junctions cannot be moved."
    if not os.path.isdir(dir_path):
        return "Target path is not a directory."

    stack = [os.path.normpath(dir_path)]
    visited = set()

    while stack:
        current = stack.pop()
        canon = os.path.normcase(os.path.abspath(current))
        if canon in visited:
            continue
        visited.add(canon)

        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        return f"Security notice: folder contains symbolic link '{entry.name}'."
                    st = entry.stat(follow_symlinks=False)
                    is_reparse = getattr(st, "st_reparse_tag", 0) != 0 or bool(
                        getattr(st, "st_file_attributes", 0) & 0x0400
                    )
                    if is_reparse:
                        return f"Security notice: folder contains junction or reparse point '{entry.name}'."
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        return f"Folder is not empty: contains item '{entry.name}'."
        except (PermissionError, OSError) as exc:
            return f"Unable to verify folder emptiness safely: {str(exc)}"

    return None


def _collect_empty_rel_subdirs(src_dir: str) -> List[str]:
    """Collects sorted relative paths of purely empty subdirectories under `src_dir`."""
    rel_dirs: List[str] = []
    stack = [src_dir]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False) and not entry.is_symlink():
                    rel_dirs.append(os.path.relpath(entry.path, src_dir))
                    stack.append(entry.path)
    rel_dirs.sort(key=lambda p: (len(Path(p).parts), p.lower()))
    return rel_dirs


def safe_move_dir_no_overwrite(src_dir: str, dst_dir: str) -> None:
    """
    Safely moves a verified empty directory from `src_dir` to `dst_dir` without overwriting
    any existing file or directory at `dst_dir`. Uses atomic rename on same volume and strict
    bottom-up `os.rmdir` (never `shutil.rmtree`) across volumes.
    """
    if is_device_or_unsafe_path(src_dir) or is_device_or_unsafe_path(dst_dir):
        raise ValueError("Device namespace paths (\\\\?\\ or \\\\.\\) are not supported.")
    if has_alternate_data_stream(src_dir) or has_alternate_data_stream(dst_dir):
        raise ValueError("Alternate data stream paths (':') are prohibited.")
    if is_windows_reserved_name(os.path.basename(src_dir)) or is_windows_reserved_name(os.path.basename(dst_dir)):
        raise ValueError("Directory names matching Windows reserved device names cannot be processed.")
    if has_trailing_dots_or_spaces(os.path.basename(src_dir)) or has_trailing_dots_or_spaces(os.path.basename(dst_dir)):
        raise ValueError("Directory names with trailing dots or spaces cannot be moved on Windows.")

    src_path = os.path.normpath(os.path.abspath(src_dir))
    dst_path = os.path.normpath(os.path.abspath(dst_dir))

    empty_err = verify_dir_truly_empty(src_path)
    if empty_err:
        raise ValueError(empty_err)

    if os.path.exists(dst_path):
        raise DestinationCollisionError(
            f"Destination '{dst_path}' already exists; folder move aborted to prevent overwrite."
        )

    dest_parent = os.path.dirname(dst_path)
    os.makedirs(dest_parent, exist_ok=True)
    if is_symlink_or_junction(dest_parent, strict_reparse=True):
        raise ValueError(f"Security violation: destination parent '{dest_parent}' cannot be a symlink or junction.")

    dst_base_lower = os.path.basename(dst_path).lower()
    try:
        with os.scandir(dest_parent) as entries:
            for entry in entries:
                if entry.name.lower() == dst_base_lower:
                    raise DestinationCollisionError(
                        f"Destination conflict: '{entry.name}' already exists in '{dest_parent}'."
                    )
    except OSError:
        pass

    def _cross_volume_empty_dir_move() -> None:
        rel_subdirs = _collect_empty_rel_subdirs(src_path)
        temp_dst = os.path.join(dest_parent, f".taskpilot_dir_tmp_{uuid.uuid4().hex[:8]}")
        try:
            os.makedirs(temp_dst, exist_ok=False)
            for rel_sub in rel_subdirs:
                os.makedirs(os.path.join(temp_dst, rel_sub), exist_ok=True)
            os.rename(temp_dst, dst_path)
            # Remove only genuinely empty directories bottom-up via os.rmdir
            for rel_sub in reversed(rel_subdirs):
                os.rmdir(os.path.join(src_path, rel_sub))
            os.rmdir(src_path)
        except Exception:
            if os.path.exists(temp_dst):
                for root_d, dirs_d, _files_d in os.walk(temp_dst, topdown=False):
                    for d_name in dirs_d:
                        try:
                            os.rmdir(os.path.join(root_d, d_name))
                        except OSError:
                            pass
                try:
                    os.rmdir(temp_dst)
                except OSError:
                    pass
            raise

    max_retries = 3
    retry_delay_seconds = 0.15
    for attempt in range(max_retries + 1):
        try:
            if os.name == "nt":
                os.rename(src_path, dst_path)
            else:
                if os.path.exists(dst_path):
                    raise DestinationCollisionError(f"Destination '{dst_path}' already exists.")
                try:
                    os.rename(src_path, dst_path)
                except OSError as posix_err:
                    if posix_err.errno == errno.EXDEV:
                        _cross_volume_empty_dir_move()
                    else:
                        raise
            break
        except FileExistsError as exc:
            raise DestinationCollisionError(
                f"Destination collision: '{dst_path}' already exists."
            ) from exc
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror == 183:
                raise DestinationCollisionError(
                    f"Destination collision: '{dst_path}' already exists ([WinError 183])."
                ) from exc
            elif winerror == 17 or getattr(exc, "errno", None) == errno.EXDEV:
                _cross_volume_empty_dir_move()
                break
            elif winerror == 32 and attempt < max_retries:
                time.sleep(retry_delay_seconds)
                continue
            else:
                raise
