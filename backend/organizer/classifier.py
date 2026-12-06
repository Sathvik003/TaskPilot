"""
TaskPilot File Organizer - Category Classifier
----------------------------------------------
Provides extension-based file categorization into standardized buckets.
No AI models or external services are used.
"""

import os
from typing import Dict, Set, Optional, Tuple, Iterable

from .utils import (
    is_unsafe_or_system_file,
    is_windows_reserved_name,
    has_trailing_dots_or_spaces,
)

# Standard categories defined in TaskPilot specification
CATEGORY_IMAGES = "Images"
CATEGORY_PDFS = "PDFs"
CATEGORY_WORD = "Word Documents"
CATEGORY_EXCEL = "Excel/Spreadsheets"
CATEGORY_POWERPOINT = "PowerPoint/Presentations"
CATEGORY_VIDEOS = "Videos"
CATEGORY_AUDIO = "Audio"
CATEGORY_ARCHIVES = "Archives"
CATEGORY_CODE = "Code"
CATEGORY_APPLICATIONS = "Applications / Installers"
CATEGORY_OTHER = "Other"

# Extension mapping to categories
EXTENSION_MAPPING: Dict[str, str] = {
    # Images
    ".png": CATEGORY_IMAGES,
    ".jpg": CATEGORY_IMAGES,
    ".jpeg": CATEGORY_IMAGES,
    ".gif": CATEGORY_IMAGES,
    ".bmp": CATEGORY_IMAGES,
    ".webp": CATEGORY_IMAGES,
    ".svg": CATEGORY_IMAGES,
    ".ico": CATEGORY_IMAGES,
    ".tiff": CATEGORY_IMAGES,
    ".tif": CATEGORY_IMAGES,
    ".heic": CATEGORY_IMAGES,
    ".heif": CATEGORY_IMAGES,
    ".raw": CATEGORY_IMAGES,
    ".avif": CATEGORY_IMAGES,

    # PDFs
    ".pdf": CATEGORY_PDFS,

    # Word Documents
    ".doc": CATEGORY_WORD,
    ".docx": CATEGORY_WORD,
    ".dot": CATEGORY_WORD,
    ".dotx": CATEGORY_WORD,
    ".odt": CATEGORY_WORD,
    ".rtf": CATEGORY_WORD,

    # Excel / Spreadsheets
    ".xls": CATEGORY_EXCEL,
    ".xlsx": CATEGORY_EXCEL,
    ".xlsm": CATEGORY_EXCEL,
    ".csv": CATEGORY_EXCEL,
    ".ods": CATEGORY_EXCEL,
    ".tsv": CATEGORY_EXCEL,

    # PowerPoint / Presentations
    ".ppt": CATEGORY_POWERPOINT,
    ".pptx": CATEGORY_POWERPOINT,
    ".odp": CATEGORY_POWERPOINT,
    ".pps": CATEGORY_POWERPOINT,
    ".ppsx": CATEGORY_POWERPOINT,

    # Videos
    ".mp4": CATEGORY_VIDEOS,
    ".mkv": CATEGORY_VIDEOS,
    ".avi": CATEGORY_VIDEOS,
    ".mov": CATEGORY_VIDEOS,
    ".wmv": CATEGORY_VIDEOS,
    ".flv": CATEGORY_VIDEOS,
    ".webm": CATEGORY_VIDEOS,
    ".m4v": CATEGORY_VIDEOS,
    ".3gp": CATEGORY_VIDEOS,
    ".mpeg": CATEGORY_VIDEOS,
    ".mpg": CATEGORY_VIDEOS,

    # Audio
    ".mp3": CATEGORY_AUDIO,
    ".wav": CATEGORY_AUDIO,
    ".flac": CATEGORY_AUDIO,
    ".aac": CATEGORY_AUDIO,
    ".ogg": CATEGORY_AUDIO,
    ".m4a": CATEGORY_AUDIO,
    ".wma": CATEGORY_AUDIO,
    ".mid": CATEGORY_AUDIO,
    ".midi": CATEGORY_AUDIO,
    ".aiff": CATEGORY_AUDIO,

    # Archives
    ".zip": CATEGORY_ARCHIVES,
    ".rar": CATEGORY_ARCHIVES,
    ".7z": CATEGORY_ARCHIVES,
    ".tar": CATEGORY_ARCHIVES,
    ".gz": CATEGORY_ARCHIVES,
    ".bz2": CATEGORY_ARCHIVES,
    ".xz": CATEGORY_ARCHIVES,
    ".iso": CATEGORY_ARCHIVES,
    ".tgz": CATEGORY_ARCHIVES,
    ".cab": CATEGORY_ARCHIVES,

    # Code
    ".js": CATEGORY_CODE,
    ".jsx": CATEGORY_CODE,
    ".ts": CATEGORY_CODE,
    ".tsx": CATEGORY_CODE,
    ".py": CATEGORY_CODE,
    ".java": CATEGORY_CODE,
    ".c": CATEGORY_CODE,
    ".cpp": CATEGORY_CODE,
    ".h": CATEGORY_CODE,
    ".hpp": CATEGORY_CODE,
    ".cs": CATEGORY_CODE,
    ".html": CATEGORY_CODE,
    ".htm": CATEGORY_CODE,
    ".css": CATEGORY_CODE,
    ".scss": CATEGORY_CODE,
    ".sass": CATEGORY_CODE,
    ".json": CATEGORY_CODE,
    ".xml": CATEGORY_CODE,
    ".yaml": CATEGORY_CODE,
    ".yml": CATEGORY_CODE,
    ".sql": CATEGORY_CODE,
    ".sh": CATEGORY_CODE,
    ".bat": CATEGORY_CODE,
    ".ps1": CATEGORY_CODE,
    ".rs": CATEGORY_CODE,
    ".go": CATEGORY_CODE,
    ".php": CATEGORY_CODE,
    ".rb": CATEGORY_CODE,
    ".swift": CATEGORY_CODE,
    ".kt": CATEGORY_CODE,
    ".lua": CATEGORY_CODE,
    ".toml": CATEGORY_CODE,
    ".ini": CATEGORY_CODE,

    # Applications / Installers / Shortcuts / Runtime Dependencies
    ".exe": CATEGORY_APPLICATIONS,
    ".msi": CATEGORY_APPLICATIONS,
    ".msix": CATEGORY_APPLICATIONS,
    ".appx": CATEGORY_APPLICATIONS,
    ".apk": CATEGORY_APPLICATIONS,
    ".dmg": CATEGORY_APPLICATIONS,
    ".pkg": CATEGORY_APPLICATIONS,
    ".deb": CATEGORY_APPLICATIONS,
    ".rpm": CATEGORY_APPLICATIONS,
    ".appimage": CATEGORY_APPLICATIONS,
    ".jar": CATEGORY_APPLICATIONS,
    ".lnk": CATEGORY_APPLICATIONS,
    ".url": CATEGORY_APPLICATIONS,
    ".desktop": CATEGORY_APPLICATIONS,
    ".appref-ms": CATEGORY_APPLICATIONS,
    ".dll": CATEGORY_APPLICATIONS,
    ".sys": CATEGORY_APPLICATIONS,
    ".ocx": CATEGORY_APPLICATIONS,
    ".cpl": CATEGORY_APPLICATIONS,
    ".scr": CATEGORY_APPLICATIONS,
    ".com": CATEGORY_APPLICATIONS,
}

# Extensions that are unsafe to move automatically during normal organization
UNSAFE_INSTALLER_AND_APP_EXTENSIONS: Set[str] = {
    ".exe",
    ".msi",
    ".msix",
    ".appx",
    ".jar",
    ".apk",
    ".dmg",
    ".pkg",
    ".deb",
    ".rpm",
    ".appimage",
    ".com",
    ".scr",
    ".cpl",
    ".dll",
    ".sys",
    ".ocx",
}

SHORTCUT_EXTENSIONS: Set[str] = {
    ".lnk",
    ".url",
    ".desktop",
    ".appref-ms",
}

APP_DIR_RUNTIME_EXTENSIONS: Set[str] = {
    ".dll",
    ".sys",
    ".ocx",
    ".pyd",
    ".so",
    ".dylib",
    ".asar",
    ".pak",
    ".node",
}

APP_DIR_INDICATOR_FILENAMES: Set[str] = {
    "unins000.exe",
    "unins000.dat",
    "uninstall.exe",
    "uninst.exe",
    "uninstall.bat",
}

APP_DIR_BUNDLE_SUBDIR_NAMES: Set[str] = {
    "_internal",
    "windowsapps",
}

ALL_CATEGORIES: Set[str] = {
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
}


def classify_file_extension(extension: str) -> str:
    """
    Given a file extension (e.g. '.pdf' or 'pdf' or ''),
    returns the standardized category name. Case-insensitive.
    """
    if not extension:
        return CATEGORY_OTHER

    clean_ext = extension.strip().lower()
    if not clean_ext.startswith("."):
        clean_ext = "." + clean_ext

    return EXTENSION_MAPPING.get(clean_ext, CATEGORY_OTHER)


def is_installed_app_directory_signature(
    dir_name: str,
    child_file_names: Iterable[str],
    child_dir_names: Iterable[str] = (),
) -> bool:
    """
    Detects whether a subdirectory represents an installed application directory
    or bundled application runtime (e.g., contains DLLs/shared libs alongside executables,
    an uninstaller executable, Electron/Python runtime folders, or a '.app' bundle).
    """
    dir_lower = (dir_name or "").strip().lower()
    if dir_lower.endswith(".app") or dir_lower in APP_DIR_BUNDLE_SUBDIR_NAMES:
        return True

    child_dirs_lower = {d.strip().lower() for d in child_dir_names}
    if "_internal" in child_dirs_lower:
        return True

    has_exe = False
    runtime_count = 0
    for fname in child_file_names:
        fn_lower = fname.strip().lower()
        if fn_lower in APP_DIR_INDICATOR_FILENAMES:
            return True
        ext = os.path.splitext(fn_lower)[1]
        if ext in {".exe", ".manifest"}:
            has_exe = True
        if ext in APP_DIR_RUNTIME_EXTENSIONS:
            runtime_count += 1

    # Two or more runtime libraries (.dll/.so/.pyd/.pak/...) OR executable paired with a runtime lib
    if runtime_count >= 2 or (has_exe and runtime_count >= 1):
        return True

    return False


def evaluate_organization_eligibility(
    filename: str,
    extension: str,
    in_installed_app_dir: bool = False,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Evaluates strictly whether a file may participate in automatic category organization,
    completely independent of scanning, classification, and duplicate detection.

    Returns: (can_organize, exclusion_reason, exclusion_category)
    """
    if is_unsafe_or_system_file(filename):
        return (
            False,
            "Unsafe, temporary, or system metadata file is excluded from organization.",
            "unsafe_or_system",
        )

    ext_lower = (extension or os.path.splitext(filename)[1]).strip().lower()
    if ext_lower and not ext_lower.startswith("."):
        ext_lower = "." + ext_lower

    if ext_lower in SHORTCUT_EXTENSIONS:
        return (
            False,
            f"Shortcut file ({ext_lower}) is excluded from normal organization to prevent breaking application links.",
            "application_shortcut",
        )

    if in_installed_app_dir:
        return (
            False,
            "File resides inside an installed application directory and is protected from reorganization.",
            "installed_app_directory",
        )

    if ext_lower in UNSAFE_INSTALLER_AND_APP_EXTENSIONS:
        return (
            False,
            f"Application or installer file ({ext_lower}) is excluded from automatic organization (still scanned for duplicates).",
            "application_installer",
        )

    return (True, None, None)


def is_file_inside_installed_app_dir(file_path: str, norm_root: str) -> bool:
    """
    Revalidates at execution time whether any parent directory of `file_path` (strictly
    below `norm_root`) matches installed application directory signatures on disk.
    """
    try:
        root_norm = os.path.normcase(os.path.abspath(norm_root))
        curr = os.path.dirname(os.path.abspath(file_path))
        while curr:
            curr_norm = os.path.normcase(curr)
            if curr_norm == root_norm or len(curr_norm) <= len(root_norm):
                break
            try:
                f_names = []
                d_names = []
                with os.scandir(curr) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            d_names.append(entry.name)
                        elif entry.is_file(follow_symlinks=False):
                            f_names.append(entry.name)
                if is_installed_app_directory_signature(os.path.basename(curr), f_names, d_names):
                    return True
            except OSError:
                return True
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            curr = parent
    except Exception:
        return False
    return False
