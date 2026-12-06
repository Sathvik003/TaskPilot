"""
TaskPilot File Organizer - Execution Engine
-------------------------------------------
Safely executes approved file organization and duplicate quarantine operations.

Guarantees & Constraints:
- Execution is strictly approval-based; only user-approved items are processed.
- Category folder creation happens ONLY during approved execution.
- Revalidates every source file (existence, size, metadata, hash) immediately before moving.
- Strictly confines operations within the approved organization root.
- Rejects symlinks, junctions, and drive root paths.
- Never overwrites existing destination files (prevents data loss).
- Never permanently deletes duplicate files (quarantines into a protected directory).
- Safe unique naming in quarantine to prevent collision without overwriting.
- Records all actions in SQLite transaction history for auditing and rollback.
"""

import os
import re
import json
import stat as stat_mod
import uuid
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Set, Tuple, Optional, Dict, Callable, Any

from .scanner import validate_folder_path
from .classifier import evaluate_organization_eligibility, is_file_inside_installed_app_dir
from .planner import CATEGORY_TO_DESTINATION_FOLDER
from .duplicates import hash_file_sha256
from .history import (
    get_db_connection,
    create_session,
    update_session_status,
    save_operation_record,
    get_session,
    get_session_records,
)

# References to unpatched DB helpers for spy/mock detection in tests
_RAW_CREATE_SESSION = create_session
_RAW_UPDATE_SESSION_STATUS = update_session_status
_RAW_SAVE_OPERATION_RECORD = save_operation_record
from .utils import (
    format_size,
    safe_move_no_overwrite,
    safe_move_dir_no_overwrite,
    verify_dir_truly_empty,
    is_path_safe_under_root,
    validate_quarantine_folder_name,
    validate_review_folder_name,
    is_windows_reserved_name,
    has_trailing_dots_or_spaces,
    is_device_or_unsafe_path,
    has_alternate_data_stream,
    is_unc_path,
    DestinationCollisionError,
    is_unsafe_or_system_file,
    is_file_modified_recently,
    get_recent_file_buffer_seconds,
    resolve_windows_desktop_path,
    get_central_duplicates_dir,
    get_empty_section_dir,
    get_empty_files_dir,
    get_empty_folders_dir,
    is_symlink_or_junction,
)
from .schemas import (
    ExecuteRequest,
    ExecuteResponse,
    OperationResult,
    DuplicateReviewPreviewRequest,
    DuplicateReviewPreviewEntry,
    DuplicateReviewPreviewResponse,
    DuplicateReviewExecuteRequest,
    EmptyReviewPreviewRequest,
    EmptyReviewPreviewEntry,
    EmptyReviewPreviewResponse,
    EmptyReviewExecuteRequest,
    QuarantineRecoveryEntry,
    QuarantineRecoveryPreviewResponse,
)

EMPTY_FILE_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_EXEC_HASH_WORKERS = min(8, max(2, os.cpu_count() or 4))
_EXEC_BATCH_SIZE = 200
_PROTECTED_EMPTY_DIR_NAMES = {
    "$recycle.bin",
    "system volume information",
    "recovery",
    "windows.old",
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
}


def _build_size_path_index(
    norm_root: str,
    exclude_dirs_lower: Optional[Set[str]] = None,
) -> Dict[int, List[str]]:
    """
    Builds an index mapping file byte size -> list of non-quarantine file paths
    in a single iterative os.scandir pass across `norm_root` (no symlinks/junctions).
    """
    size_index: Dict[int, List[str]] = defaultdict(list)
    excl = {d.lower() for d in (exclude_dirs_lower or set())}
    stack = [norm_root]
    visited: Set[str] = set()

    while stack:
        curr = stack.pop()
        curr_key = os.path.normcase(os.path.abspath(curr))
        if curr_key in visited:
            continue
        visited.add(curr_key)
        try:
            with os.scandir(curr) as entries:
                for entry in entries:
                    name_lower = entry.name.lower()
                    if name_lower.startswith(".taskpilot_quarantine"):
                        continue
                    epath_norm = os.path.normcase(os.path.abspath(entry.path))
                    if epath_norm in excl:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        st = entry.stat(follow_symlinks=False)
                        is_reparse = getattr(st, "st_reparse_tag", 0) != 0 or bool(
                            getattr(st, "st_file_attributes", 0) & 0x0400
                        )
                        if is_reparse:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            size_index[st.st_size].append(os.path.normpath(entry.path))
                    except (PermissionError, OSError):
                        continue
        except (PermissionError, OSError):
            continue
    return size_index


def find_verified_retained_copy(
    src: str,
    current_hash: str,
    norm_root: str,
    quarantine_paths_set: Set[str],
    candidate_retained_path: Optional[str] = None,
    expected_size: Optional[int] = None,
    norm_quarantine_dir: Optional[str] = None,
    verified_retained_cache: Optional[Dict[str, Optional[str]]] = None,
    fallback_size_index: Optional[Dict[int, List[str]]] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Independently verifies that at least one valid copy of the duplicate file
    exists and remains outside quarantine within the organization root.
    Uses cached retained verification results and optional size index to keep large
    batches fast instead of walking `norm_root` repeatedly.
    """
    src_norm = str(Path(src).resolve()).lower()
    hash_key = current_hash.lower()

    # Fast cached check if another copy in the same group already verified a retained file
    if verified_retained_cache is not None and hash_key in verified_retained_cache:
        cached = verified_retained_cache[hash_key]
        if cached and cached.lower() != src_norm and cached.lower() not in quarantine_paths_set:
            if os.path.isfile(cached) and not is_symlink_or_junction(cached, strict_reparse=True):
                return True, cached

    # Strategy 1: Check explicitly nominated companion retained path
    if candidate_retained_path:
        try:
            cand_norm = str(Path(candidate_retained_path).resolve())
            if (
                is_path_safe_under_root(norm_root, cand_norm)
                and cand_norm.lower() not in quarantine_paths_set
                and (not norm_quarantine_dir or not is_path_safe_under_root(norm_quarantine_dir, cand_norm))
                and cand_norm.lower() != src_norm
                and os.path.isfile(cand_norm)
                and not is_symlink_or_junction(cand_norm, strict_reparse=True)
            ):
                cand_hash = hash_file_sha256(cand_norm, expected_size=expected_size)
                if cand_hash and cand_hash.lower() == hash_key:
                    if verified_retained_cache is not None:
                        verified_retained_cache[hash_key] = cand_norm
                    return True, cand_norm
        except Exception:
            pass

    # Strategy 2 (Indexed if supplied, avoiding per-item os.walk on large folders)
    if fallback_size_index is not None and expected_size is not None:
        for fpath_norm in fallback_size_index.get(expected_size, ()):
            f_low = fpath_norm.lower()
            if f_low in quarantine_paths_set or f_low == src_norm:
                continue
            if norm_quarantine_dir and is_path_safe_under_root(norm_quarantine_dir, fpath_norm):
                continue
            if not is_path_safe_under_root(norm_root, fpath_norm):
                continue
            if not os.path.isfile(fpath_norm) or is_symlink_or_junction(fpath_norm, strict_reparse=True):
                continue
            fhash = hash_file_sha256(fpath_norm, expected_size=expected_size)
            if fhash and fhash.lower() == hash_key:
                if verified_retained_cache is not None:
                    verified_retained_cache[hash_key] = fpath_norm
                return True, fpath_norm
        return False, None

    # Legacy fallback walk when called standalone without prebuilt index
    try:
        quarantine_base = os.path.basename(norm_quarantine_dir).lower() if norm_quarantine_dir else None
        for dirpath, dirnames, filenames in os.walk(norm_root, followlinks=False):
            dirnames[:] = [
                d for d in dirnames
                if not d.lower().startswith(".taskpilot_quarantine")
                and (not quarantine_base or d.lower() != quarantine_base)
            ]
            for fname in filenames:
                fpath = os.path.join(dirpath, fname)
                try:
                    fpath_norm = str(Path(fpath).resolve())
                    if norm_quarantine_dir and is_path_safe_under_root(norm_quarantine_dir, fpath_norm):
                        continue
                    if fpath_norm.lower() in quarantine_paths_set or fpath_norm.lower() == src_norm:
                        continue
                    if not is_path_safe_under_root(norm_root, fpath_norm) or os.path.islink(fpath_norm):
                        continue
                    if not os.path.isfile(fpath_norm):
                        continue
                    stat_res = os.stat(fpath_norm, follow_symlinks=False)
                    if expected_size is not None and stat_res.st_size != expected_size:
                        continue
                    fhash = hash_file_sha256(fpath_norm)
                    if fhash and fhash.lower() == hash_key:
                        if verified_retained_cache is not None:
                            verified_retained_cache[hash_key] = fpath_norm
                        return True, fpath_norm
                except (PermissionError, OSError):
                    continue
    except Exception:
        pass

    return False, None


def get_safe_quarantine_path(quarantine_dir: str, filename: str) -> str:
    """
    Computes a non-overwriting destination path inside the quarantine directory.
    If 'filename' already exists in quarantine, appends a unique timestamp and short ID.
    """
    target = os.path.normpath(os.path.join(quarantine_dir, filename))
    if not os.path.exists(target):
        return target

    base, ext = os.path.splitext(filename)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    counter = 1
    while True:
        unique_name = f"{base}_dup_{timestamp}_{counter}{ext}"
        candidate = os.path.normpath(os.path.join(quarantine_dir, unique_name))
        if not os.path.exists(candidate):
            return candidate
        counter += 1


class ReservedNameIndex:
    """
    O(1) case-insensitive destination name allocator that scans `target_dir` once
    and tracks reserved filenames across an entire preview or execution batch.
    """

    def __init__(self, target_dir: str):
        self.target_dir = os.path.normpath(target_dir)
        self._used_lower: Set[str] = set()
        if os.path.isdir(self.target_dir):
            try:
                with os.scandir(self.target_dir) as entries:
                    self._used_lower = {entry.name.lower() for entry in entries}
            except OSError:
                self._used_lower = set()

    def allocate(self, item_name: str, is_dir: bool = False) -> str:
        name_lower = item_name.lower()
        target = os.path.normpath(os.path.join(self.target_dir, item_name))
        if name_lower not in self._used_lower and not os.path.exists(target):
            self._used_lower.add(name_lower)
            return target

        if is_dir:
            base, ext = item_name, ""
        else:
            base, ext = os.path.splitext(item_name)

        counter = 1
        while True:
            candidate_name = f"{base}_dup_{counter}{ext}"
            cand_lower = candidate_name.lower()
            candidate = os.path.normpath(os.path.join(self.target_dir, candidate_name))
            if cand_lower not in self._used_lower and not os.path.exists(candidate):
                self._used_lower.add(cand_lower)
                return candidate
            counter += 1


def _get_safe_non_overwrite_dest(
    review_dir: str,
    item_name: str,
    reserved_paths: Optional[Set[str]] = None,
    is_dir: bool = False,
) -> str:
    """
    Computes a non-overwriting file or folder destination inside `review_dir`.
    Checks disk existence (case-insensitively) and batch reservations.
    """
    reserved_set = {p.lower() for p in (reserved_paths or set())}
    existing_lower: Set[str] = set()
    if os.path.isdir(review_dir):
        try:
            with os.scandir(review_dir) as entries:
                existing_lower = {entry.name.lower() for entry in entries}
        except OSError:
            existing_lower = set()

    def _is_available(candidate_path: str) -> bool:
        c_name_lower = os.path.basename(candidate_path).lower()
        return (
            not os.path.exists(candidate_path)
            and c_name_lower not in existing_lower
            and candidate_path.lower() not in reserved_set
        )

    target = os.path.normpath(os.path.join(review_dir, item_name))
    if _is_available(target):
        return target

    if is_dir:
        base, ext = item_name, ""
    else:
        base, ext = os.path.splitext(item_name)

    counter = 1
    while True:
        candidate_name = f"{base}_dup_{counter}{ext}"
        candidate = os.path.normpath(os.path.join(review_dir, candidate_name))
        if _is_available(candidate):
            return candidate
        counter += 1


def get_safe_duplicate_review_path(
    review_dir: str,
    filename: str,
    reserved_paths: Optional[Set[str]] = None,
) -> str:
    """
    Computes a non-overwriting destination path inside the central review directory.
    If 'filename' already exists on disk (case-insensitively) or was allocated to
    another entry in the same batch, appends a safe numbered suffix e.g. 'photo_dup_1.jpg'.
    """
    return _get_safe_non_overwrite_dest(review_dir, filename, reserved_paths=reserved_paths, is_dir=False)


def get_safe_empty_folder_path(
    empty_folders_dir: str,
    folder_name: str,
    reserved_paths: Optional[Set[str]] = None,
) -> str:
    """
    Computes a non-overwriting destination directory path inside Empty Folders/.
    Preserves full folder name and appends '_dup_<counter>' if colliding.
    """
    return _get_safe_non_overwrite_dest(empty_folders_dir, folder_name, reserved_paths=reserved_paths, is_dir=True)


def _validate_raw_source_path(raw_src: str, unsafe_system_msg: str) -> Optional[str]:
    """
    Validates raw source path syntax and filename safety before resolution.
    Returns an error message if unsafe/prohibited, otherwise None.
    """
    if is_device_or_unsafe_path(raw_src):
        return "Security violation: device namespace paths (\\\\?\\ or \\\\.\\) are not supported."
    if has_alternate_data_stream(raw_src):
        return "Security violation: alternate data stream syntax (':') is prohibited."
    if is_unc_path(raw_src):
        return "Security violation: UNC network paths are not supported."

    raw_filename = os.path.basename(raw_src)
    if is_windows_reserved_name(raw_filename):
        return "Security notice: filename matches Windows reserved device name."
    if has_trailing_dots_or_spaces(raw_filename):
        return "Unsafe filename: filenames with trailing dots or spaces are unsupported on Windows."
    if is_unsafe_or_system_file(raw_filename):
        return unsafe_system_msg
    return None


def _persist_session_create(
    session_id: str,
    root_path: str,
    total_requested: int,
    status: str = "IN_PROGRESS",
    summary_json: Optional[str] = None,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    if create_session is _RAW_CREATE_SESSION and conn is not None:
        _RAW_CREATE_SESSION(
            session_id=session_id,
            root_path=root_path,
            total_requested=total_requested,
            status=status,
            summary_json=summary_json,
            db_path=db_path,
            conn=conn,
        )
    else:
        create_session(
            session_id=session_id,
            root_path=root_path,
            total_requested=total_requested,
            status=status,
            summary_json=summary_json,
            db_path=db_path,
        )


def _persist_session_update(
    session_id: str,
    status: str,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    summary_json: Optional[str] = None,
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    if update_session_status is _RAW_UPDATE_SESSION_STATUS and conn is not None:
        _RAW_UPDATE_SESSION_STATUS(
            session_id=session_id,
            status=status,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            summary_json=summary_json,
            db_path=db_path,
            conn=conn,
        )
    else:
        update_session_status(
            session_id=session_id,
            status=status,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            summary_json=summary_json,
            db_path=db_path,
        )


def _persist_op_record(
    record: Dict[str, Any],
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> int:
    if save_operation_record is _RAW_SAVE_OPERATION_RECORD and conn is not None:
        return _RAW_SAVE_OPERATION_RECORD(record, db_path=db_path, conn=conn)
    return save_operation_record(record, db_path=db_path)


def _batch_prehash_files(paths: List[str]) -> Dict[str, Optional[str]]:
    """
    Computes SHA-256 digests for a batch of source paths concurrently using bounded
    threads when large, or sequentially for small batches.
    """
    results: Dict[str, Optional[str]] = {}
    unique_paths = list(dict.fromkeys(paths))
    if not unique_paths:
        return results
    if len(unique_paths) < 16 or _EXEC_HASH_WORKERS <= 1:
        for p in unique_paths:
            results[p] = hash_file_sha256(p)
        return results

    with ThreadPoolExecutor(max_workers=_EXEC_HASH_WORKERS) as pool:
        future_map = {pool.submit(hash_file_sha256, p): p for p in unique_paths}
        for fut in as_completed(future_map):
            p = future_map[fut]
            try:
                results[p] = fut.result()
            except Exception:
                results[p] = None
    return results


def _record_non_completed_op(
    operation_results: List[OperationResult],
    session_id: str,
    now_iso: str,
    original_path: str,
    destination_path: str,
    operation_type: str,
    op_status: str,
    message: str,
    db_path: Optional[str],
    file_size_bytes: int = 0,
    sha256_hash: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    """Appends a SKIPPED or FAILED OperationResult and persists its SQLite record."""
    op_res = OperationResult(
        original_path=original_path,
        destination_path=destination_path,
        operation_type=operation_type,
        status=op_status,
        message=message,
    )
    operation_results.append(op_res)
    _persist_op_record(
        {
            "session_id": session_id,
            "timestamp": now_iso,
            "original_path": original_path,
            "destination_path": destination_path,
            "operation_type": operation_type,
            "file_size_bytes": file_size_bytes,
            "sha256_hash": sha256_hash,
            "status": op_status,
            "error_message": message,
            "rolled_back": 0,
        },
        db_path=db_path,
        conn=conn,
    )


def _recover_from_log_failure(
    dest_path: str,
    src: str,
    filename: str,
    log_err: Exception,
    operation_type: str,
    move_label: str,
    restored_noun: str,
) -> OperationResult:
    """Attempts to restore a moved file when immediate SQLite logging fails."""
    recovery_ok = False
    recovery_detail = ""
    try:
        safe_move_no_overwrite(dest_path, src)
        recovery_ok = True
    except Exception as rec_err:
        recovery_detail = str(rec_err)

    if recovery_ok:
        prefix = f"{restored_noun} " if restored_noun else ""
        err_msg = (
            f"Transaction logging failed ({str(log_err)}). "
            f"Safe recovery succeeded: restored {prefix}'{filename}' back to original path."
        )
    else:
        err_msg = (
            f"CRITICAL INCONSISTENCY: {move_label} succeeded, but transaction logging failed ({str(log_err)}) "
            f"and safe recovery failed ({recovery_detail}). File remains at '{dest_path}'."
        )
    return OperationResult(
        original_path=src,
        destination_path=dest_path,
        operation_type=operation_type,
        status="FAILED",
        message=err_msg,
    )


def _canonical_path_lower(path: str) -> str:
    """Resolves symlinks and Windows 8.3 short names consistently for deduplicated set lookups."""
    try:
        return str(Path(path).resolve()).lower()
    except Exception:
        return os.path.normpath(path).lower()


def _compute_session_status(completed_count: int, total_requested: int, failed_count: int) -> str:
    """Computes overall session status from operation tallies."""
    if completed_count == total_requested:
        return "COMPLETED"
    if completed_count > 0:
        return "PARTIALLY_COMPLETED"
    if failed_count > 0:
        return "FAILED"
    return "SKIPPED"


def _finalize_interrupted_session(
    session_id: str,
    completed_count: int,
    skipped_count: int,
    failed_count: int,
    db_path: Optional[str],
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    """Ensures an IN_PROGRESS session is finalized if execution exits unexpectedly."""
    try:
        curr = get_session(session_id, db_path=db_path)
        if curr and curr["status"] == "IN_PROGRESS":
            fallback_status = "PARTIALLY_COMPLETED" if completed_count > 0 else "FAILED"
            _persist_session_update(
                session_id=session_id,
                status=fallback_status,
                completed_count=completed_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                db_path=db_path,
                conn=conn,
            )
    except Exception:
        pass


def execute_organization_plan(
    request: ExecuteRequest,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    existing_session_id: Optional[str] = None,
    skip_paths_lower: Optional[Set[str]] = None,
) -> ExecuteResponse:
    """
    Executes the approved organization (and optional legacy quarantine) actions.
    Uses persistent SQLite connection reuse for durable incremental logging across
    tens of thousands of files, bounded concurrent batch hashing, and resume safety.
    """
    if recent_buffer_seconds is None:
        recent_buffer_seconds = get_recent_file_buffer_seconds()

    # 1. Validate root directory safety
    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)

    # 2. Validate quarantine destination path with strict safety rules
    quarantine_folder = validate_quarantine_folder_name(request.quarantine_folder_name, norm_root)
    norm_quarantine_dir = os.path.normpath(os.path.join(norm_root, quarantine_folder))

    # 3. Check that at least one action is requested
    moves = request.approved_moves or []
    quarantines = request.approved_quarantines or []
    total_requested = len(moves) + len(quarantines)

    if total_requested == 0:
        raise ValueError("No files were approved for organization or quarantine.")

    session_id = existing_session_id or f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    already_processed_lower: Set[str] = {_canonical_path_lower(p) for p in (skip_paths_lower or set())}

    operation_results: List[OperationResult] = []
    completed_count = 0
    skipped_count = 0
    failed_count = 0
    processed_in_run = 0
    recent_errors: List[str] = []

    def _emit_progress(phase_label: str) -> None:
        if progress_callback:
            progress_callback({
                "phase": "organizing",
                "phase_label": phase_label,
                "completed_count": completed_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
                "processed_count": completed_count + skipped_count + failed_count,
                "recent_errors": list(recent_errors[-10:]),
            })

    session_meta = json.dumps({"operation_type": "NORMAL_ORGANIZATION"})
    db_conn = get_db_connection(db_path)

    try:
        if existing_session_id:
            prior_recs = get_session_records(existing_session_id, db_path=db_path)
            for pr in prior_recs:
                if pr["status"] in ("COMPLETED", "ROLLED_BACK", "SKIPPED"):
                    already_processed_lower.add(_canonical_path_lower(pr["original_path"]))
                if pr["status"] in ("COMPLETED", "ROLLED_BACK"):
                    completed_count += 1
                elif pr["status"] == "SKIPPED":
                    skipped_count += 1
                elif pr["status"] == "FAILED":
                    failed_count += 1
            _persist_session_update(
                session_id=session_id,
                status="IN_PROGRESS",
                completed_count=completed_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                db_path=db_path,
                conn=db_conn,
            )
        else:
            _persist_session_create(
                session_id=session_id,
                root_path=norm_root,
                total_requested=total_requested,
                status="IN_PROGRESS",
                summary_json=session_meta if not quarantines else "{}",
                db_path=db_path,
                conn=db_conn,
            )

        # ─────────────────────────────────────────────────────────────────
        # Phase A: Execute Approved File Moves (Category Organization)
        # ─────────────────────────────────────────────────────────────────
        dest_dirs_created: Set[str] = set()
        for batch_start in range(0, len(moves), _EXEC_BATCH_SIZE):
            batch_moves = moves[batch_start: batch_start + _EXEC_BATCH_SIZE]

            # Pre-validate paths in batch and concurrently hash eligible source files
            resolved_batch: List[Tuple[Any, Optional[str], Optional[str], str, str, str, Optional[str]]] = []
            hash_targets: List[str] = []
            for move_item in batch_moves:
                raw_src = move_item.original_path
                raw_err = _validate_raw_source_path(
                    raw_src,
                    "Safety violation: active download, temporary, or protected system file cannot be organized.",
                )
                if raw_err:
                    resolved_batch.append((move_item, None, None, "", "", "", raw_err))
                    continue

                try:
                    src = str(Path(raw_src).resolve())
                except Exception:
                    src = os.path.normpath(raw_src)

                if src.lower() in already_processed_lower:
                    continue

                dest_folder = CATEGORY_TO_DESTINATION_FOLDER.get(move_item.category, "Other")
                dest_dir = os.path.normpath(os.path.join(norm_root, dest_folder))
                filename = os.path.basename(src)
                dest_path = os.path.normpath(os.path.join(dest_dir, filename))

                if (
                    is_path_safe_under_root(norm_root, src)
                    and is_path_safe_under_root(norm_root, dest_path)
                    and src.lower() != dest_path.lower()
                    and not os.path.exists(dest_path)
                    and not is_symlink_or_junction(src, strict_reparse=True)
                    and os.path.isfile(src)
                ):
                    hash_targets.append(src)
                resolved_batch.append((move_item, src, dest_folder, dest_dir, filename, dest_path, None))

            precomputed_hashes = _batch_prehash_files(hash_targets)

            for move_item, src, dest_folder, dest_dir, filename, dest_path, raw_err in resolved_batch:
                processed_in_run += 1
                if raw_err:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, move_item.original_path, "",
                        "ORGANIZE_MOVE", "SKIPPED", raw_err, db_path, conn=db_conn,
                    )
                    continue

                assert src is not None and dest_folder is not None

                # Revalidation 1: Path containment
                if not is_path_safe_under_root(norm_root, src):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        "Security violation: source file path is outside the approved root directory.",
                        db_path, conn=db_conn,
                    )
                    continue

                if not is_path_safe_under_root(norm_root, dest_path):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        "Security violation: destination path traverses outside the approved root directory.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 2: Symlink / junction rejection
                if is_symlink_or_junction(src, strict_reparse=True):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        "Security notice: symbolic links and junctions cannot be moved.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 2b: Protect applications, installers, shortcuts, and installed app dirs
                can_org, org_reason, _ = evaluate_organization_eligibility(
                    filename,
                    os.path.splitext(filename)[1],
                    in_installed_app_dir=is_file_inside_installed_app_dir(src, norm_root),
                )
                if not can_org:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        org_reason or "Protected application file excluded from automatic organization.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 3: File existence
                if not os.path.isfile(src):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        "Source file no longer exists on disk.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 4: Metadata verification
                try:
                    stat_res = os.stat(src, follow_symlinks=False)
                    current_size = stat_res.st_size

                    if is_file_modified_recently(stat_res, buffer_seconds=recent_buffer_seconds):
                        skipped_count += 1
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, dest_path,
                            "ORGANIZE_MOVE", "SKIPPED",
                            "Safety notice: file was modified within the last 60 seconds (active write buffer).",
                            db_path, file_size_bytes=current_size, conn=db_conn,
                        )
                        continue

                    if move_item.expected_size_bytes is not None and current_size != move_item.expected_size_bytes:
                        skipped_count += 1
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, dest_path,
                            "ORGANIZE_MOVE", "SKIPPED",
                            "File size changed since preview was generated. Movement aborted for safety.",
                            db_path, file_size_bytes=current_size, conn=db_conn,
                        )
                        continue
                except (PermissionError, OSError) as stat_err:
                    failed_count += 1
                    err_msg = f"Access error checking source file: {str(stat_err)}"
                    recent_errors.append(f"{filename}: {err_msg}")
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "FAILED",
                        err_msg, db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 5: Already in place check
                if src.lower() == dest_path.lower():
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        "File is already in its designated category directory.",
                        db_path, file_size_bytes=current_size, conn=db_conn,
                    )
                    continue

                # Revalidation 6: Destination collision check (Never overwrite!)
                if os.path.exists(dest_path):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        f"Destination conflict: a file named '{filename}' already exists in '{dest_folder}/'.",
                        db_path, file_size_bytes=current_size, conn=db_conn,
                    )
                    continue

                # Execute File Move with atomic non-overwrite protection
                try:
                    src_hash = precomputed_hashes.get(src) or hash_file_sha256(src)

                    if dest_dir not in dest_dirs_created:
                        os.makedirs(dest_dir, exist_ok=True)
                        dest_dirs_created.add(dest_dir)
                    safe_move_no_overwrite(src, dest_path)

                    if not os.path.isfile(dest_path):
                        raise OSError("Verification failed: destination file was not found after move.")

                    db_record = {
                        "session_id": session_id,
                        "timestamp": now_iso,
                        "original_path": src,
                        "destination_path": dest_path,
                        "operation_type": "ORGANIZE_MOVE",
                        "file_size_bytes": current_size,
                        "sha256_hash": src_hash,
                        "status": "COMPLETED",
                        "error_message": None,
                        "rolled_back": 0,
                    }
                    try:
                        _persist_op_record(db_record, db_path=db_path, conn=db_conn)
                        completed_count += 1
                        already_processed_lower.add(src.lower())
                        operation_results.append(
                            OperationResult(
                                original_path=src,
                                destination_path=dest_path,
                                operation_type="ORGANIZE_MOVE",
                                status="COMPLETED",
                                file_size_bytes=current_size,
                                message=f"Moved to {dest_folder}/",
                            )
                        )
                    except Exception as log_err:
                        failed_count += 1
                        rec_op = _recover_from_log_failure(
                            dest_path, src, filename, log_err,
                            "ORGANIZE_MOVE", "Filesystem move", "",
                        )
                        recent_errors.append(rec_op.message)
                        operation_results.append(rec_op)

                except DestinationCollisionError:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "SKIPPED",
                        f"Destination conflict: '{filename}' already exists at destination (prevented overwrite).",
                        db_path, file_size_bytes=current_size, conn=db_conn,
                    )

                except (PermissionError, OSError) as move_err:
                    failed_count += 1
                    err_msg = f"Failed to move file: {str(move_err)}"
                    recent_errors.append(f"{filename}: {err_msg}")
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_path,
                        "ORGANIZE_MOVE", "FAILED",
                        err_msg, db_path, file_size_bytes=current_size, conn=db_conn,
                    )

                if processed_in_run % 50 == 0:
                    _emit_progress(f"Organizing files ({completed_count + skipped_count + failed_count:,} / {total_requested:,})...")

            _emit_progress(f"Organizing files ({completed_count + skipped_count + failed_count:,} / {total_requested:,})...")

        # ─────────────────────────────────────────────────────────────────
        # Phase B: Execute Approved Duplicate Quarantines
        # ─────────────────────────────────────────────────────────────────
        # Build set of all paths targeted for quarantine in this execution (canonical lowercased)
        all_quarantine_paths = set()
        for q in quarantines:
            try:
                all_quarantine_paths.add(str(Path(q.original_path).resolve()).lower())
            except Exception:
                all_quarantine_paths.add(os.path.normpath(q.original_path).lower())

        for quar_item in quarantines:
            raw_src = quar_item.original_path

            # Revalidation 0: Windows filesystem edge cases & unsafe path syntax
            raw_err = _validate_raw_source_path(
                raw_src,
                "Safety violation: active download, temporary, or protected system file cannot be quarantined.",
            )
            if raw_err:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, raw_src, "",
                    "QUARANTINE_MOVE", "SKIPPED", raw_err, db_path,
                )
                continue

            try:
                src = str(Path(quar_item.original_path).resolve())
            except Exception:
                src = os.path.normpath(quar_item.original_path)
            filename = os.path.basename(src)

            # Revalidation 1: Path containment
            if not is_path_safe_under_root(norm_root, src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "Security violation: duplicate path is outside the approved root directory.",
                    db_path,
                )
                continue

            # Revalidation 2: Symlink rejection
            if os.path.islink(src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "Security notice: symbolic links cannot be quarantined.",
                    db_path,
                )
                continue

            # Revalidation 3: Mandatory Expected Hash Validation (Reject missing/malformed hashes)
            expected_hash_clean = (quar_item.expected_hash or "").strip().lower()
            if not expected_hash_clean or not re.match(r"^[a-f0-9]{64}$", expected_hash_clean):
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "FAILED",
                    "Security violation: malformed or missing mandatory expected_hash (must be 64-character SHA-256 hex digest).",
                    db_path,
                )
                continue

            # Revalidation 4: File existence and recent modification buffer
            if not os.path.isfile(src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "Duplicate file no longer exists on disk.",
                    db_path,
                )
                continue

            if is_file_modified_recently(src, buffer_seconds=recent_buffer_seconds):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "Safety notice: file was modified within the last 60 seconds (active write buffer).",
                    db_path,
                )
                continue

            # Revalidation 5: Retained copy advisory protection
            if quar_item.is_retained_copy and not quar_item.override_retained:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "Protection notice: this copy was recommended to retain. Override required to quarantine.",
                    db_path,
                )
                continue

            # Revalidation 6: Cryptographic Hash Verification immediately before quarantine
            current_hash = hash_file_sha256(src)
            if not current_hash or current_hash.lower() != expected_hash_clean:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "QUARANTINE_MOVE", "SKIPPED",
                    "File content changed since scan (hash mismatch). Quarantine aborted for safety.",
                    db_path, sha256_hash=current_hash,
                )
                continue

            try:
                stat_res = os.stat(src, follow_symlinks=False)
                current_size = stat_res.st_size
            except OSError:
                current_size = 0

            # Revalidation 7: Backend Duplicate Retention Invariant
            # Independently verifies that at least one verified copy remains outside quarantine within norm_root.
            has_retained, _ = find_verified_retained_copy(
                src=src,
                current_hash=current_hash,
                norm_root=norm_root,
                quarantine_paths_set=all_quarantine_paths,
                candidate_retained_path=quar_item.retained_copy_path,
                expected_size=current_size,
                norm_quarantine_dir=norm_quarantine_dir,
            )

            if not has_retained:
                override_input = (request.quarantine_all_override_confirmation or "").strip()
                expected_token = f"CONFIRM_QUARANTINE_ALL_{current_hash.upper()}"
                # Strictly scoped to the exact 64-character hash of this duplicate group.
                # Generic tokens (e.g. "CONFIRM_QUARANTINE_ALL") or tokens for other groups are strictly rejected.
                provided_tokens = {
                    t.strip().upper()
                    for t in re.split(r"[,;\s]+", override_input)
                    if t.strip() and re.match(r"^CONFIRM_QUARANTINE_ALL_[A-F0-9]{64}$", t.strip(), re.IGNORECASE)
                }
                is_override_confirmed = expected_token in provided_tokens

                if not is_override_confirmed:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "QUARANTINE_MOVE", "SKIPPED",
                        (
                            f"Duplicate retention invariant: All copies of duplicate group (hash {current_hash[:8]}...) "
                            f"are targeted for quarantine. At least one verified copy must remain outside quarantine."
                        ),
                        db_path, file_size_bytes=current_size, sha256_hash=current_hash,
                    )
                    continue

            # Compute safe non-overwriting quarantine destination path
            os.makedirs(norm_quarantine_dir, exist_ok=True)
            dest_quarantine_path = get_safe_quarantine_path(norm_quarantine_dir, filename)

            # Execute Quarantine Move (NEVER PERMANENT DELETION)
            try:
                safe_move_no_overwrite(src, dest_quarantine_path)

                if not os.path.isfile(dest_quarantine_path):
                    raise OSError("Verification failed: file was not found in quarantine after move.")

                # Persist completed quarantine operation immediately
                db_record = {
                    "session_id": session_id,
                    "timestamp": now_iso,
                    "original_path": src,
                    "destination_path": dest_quarantine_path,
                    "operation_type": "QUARANTINE_MOVE",
                    "file_size_bytes": current_size,
                    "sha256_hash": current_hash,
                    "status": "COMPLETED",
                    "error_message": None,
                    "rolled_back": 0,
                }
                try:
                    save_operation_record(db_record, db_path=db_path)
                    completed_count += 1
                    operation_results.append(
                        OperationResult(
                            original_path=src,
                            destination_path=dest_quarantine_path,
                            operation_type="QUARANTINE_MOVE",
                            status="COMPLETED",
                            file_size_bytes=current_size,
                            message=f"Safely quarantined in {quarantine_folder}/",
                        )
                    )
                except Exception as log_err:
                    failed_count += 1
                    operation_results.append(
                        _recover_from_log_failure(
                            dest_quarantine_path, src, filename, log_err,
                            "QUARANTINE_MOVE", "Quarantine move", "duplicate",
                        )
                    )

            except DestinationCollisionError:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_quarantine_path,
                    "QUARANTINE_MOVE", "FAILED",
                    f"Quarantine destination conflict: '{filename}' collision detected in quarantine directory.",
                    db_path, file_size_bytes=current_size, sha256_hash=current_hash,
                )

            except (PermissionError, OSError) as quar_err:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_quarantine_path,
                    "QUARANTINE_MOVE", "FAILED",
                    f"Failed to quarantine duplicate file: {str(quar_err)}",
                    db_path, file_size_bytes=current_size, sha256_hash=current_hash,
                )

        # Update final session status using shared connection before closing
        session_status = _compute_session_status(completed_count, total_requested, failed_count)

        _persist_session_update(
            session_id=session_id,
            status=session_status,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            db_path=db_path,
            conn=db_conn,
        )

        return ExecuteResponse(
            session_id=session_id,
            root_path=norm_root,
            status=session_status,
            total_requested=total_requested,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            operations=operation_results,
            message=(
                f"Execution {session_status.lower()}: {completed_count} completed, "
                f"{skipped_count} skipped, {failed_count} failed."
            ),
        )

    finally:
        try:
            _finalize_interrupted_session(
                session_id, completed_count, skipped_count, failed_count, db_path, conn=db_conn
            )
        finally:
            try:
                db_conn.close()
            except Exception:
                pass


def preview_duplicate_review_plan(
    request: DuplicateReviewPreviewRequest,
    desktop_dir_override: Optional[str] = None,
) -> DuplicateReviewPreviewResponse:
    """
    Calculates proposed destinations for selected duplicate files into the single
    central Windows Desktop\\Duplicates folder.
    - Resolves the real Windows Desktop path (supporting redirected OneDrive Desktop).
    - Never creates the destination inside Downloads, Documents, Pictures, or other scanned roots.
    - Strictly protects the retained original copy: never moves the retained original.
    - Resolves destination paths with non-overwriting collision prevention.
    - Returns structured preview entries without performing any filesystem mutation.
    """
    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)

    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_dir_override)
    review_folder = validate_review_folder_name(request.review_folder_name, str(desktop_dir))
    if review_folder.lower() != "duplicates":
        raise ValueError(
            "Duplicate review destination must be the central 'Desktop\\Duplicates' folder."
        )
    norm_review_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)

    entries: List[DuplicateReviewPreviewEntry] = []
    dest_allocator = ReservedNameIndex(norm_review_dir)

    eligible_moves = 0
    conflicts_count = 0
    retained_protected_count = 0

    # Per-parent-directory and retained-path caches eliminate redundant O(N) Win32 resolve/reparse syscalls
    parent_dir_cache: Dict[str, Tuple[str, bool, bool, bool]] = {}
    retained_resolve_cache: Dict[str, str] = {}

    def _get_parent_info(raw_parent: str) -> Tuple[str, bool, bool, bool]:
        key = os.path.normcase(raw_parent)
        cached = parent_dir_cache.get(key)
        if cached is not None:
            return cached
        try:
            res_parent = str(Path(raw_parent).resolve())
        except Exception:
            res_parent = os.path.normpath(raw_parent)
        under_root = is_path_safe_under_root(norm_root, res_parent)
        under_rev = is_path_safe_under_root(norm_review_dir, res_parent)
        dir_symlink = is_symlink_or_junction(res_parent, strict_reparse=True)
        info = (res_parent, under_root, under_rev, dir_symlink)
        parent_dir_cache[key] = info
        return info

    for item in request.selected_duplicates:
        raw_src = item.original_path
        filename = os.path.basename(raw_src)

        # Basic path safety check
        if is_device_or_unsafe_path(raw_src) or has_alternate_data_stream(raw_src) or is_unc_path(raw_src):
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=raw_src,
                    filename=filename,
                    proposed_destination_path="",
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=False,
                    can_move=False,
                    conflict_reason="Unsafe path syntax (device path, ADS, or UNC path is prohibited).",
                )
            )
            conflicts_count += 1
            continue

        raw_parent = os.path.dirname(raw_src)
        res_parent, dir_under_root, dir_under_review, dir_symlink = _get_parent_info(raw_parent)
        src = os.path.normpath(os.path.join(res_parent, filename))

        # Check leaf attributes with a single os.lstat call; only fall back to deep resolve if reparse bit is set
        try:
            st = os.lstat(src)
        except OSError:
            st = None

        leaf_reparse = bool(
            st is not None and (stat_mod.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & 0x400))
        )
        if leaf_reparse:
            try:
                src = str(Path(src).resolve())
            except Exception:
                pass
            under_root = is_path_safe_under_root(norm_root, src)
            under_review = is_path_safe_under_root(norm_review_dir, src)
        else:
            under_root = dir_under_root and filename not in ("", ".", "..")
            under_review = dir_under_review

        # 1. Path containment check
        if not under_root:
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=src,
                    filename=filename,
                    proposed_destination_path="",
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=False,
                    can_move=False,
                    conflict_reason="Path escapes organization root.",
                )
            )
            conflicts_count += 1
            continue

        # 2. Check if already inside central Desktop\Duplicates directory
        if under_review:
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=src,
                    filename=filename,
                    proposed_destination_path=src,
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=False,
                    can_move=False,
                    conflict_reason="File is already inside the central 'Desktop\\Duplicates' review directory.",
                )
            )
            conflicts_count += 1
            continue

        # 3. Symlink and junction check
        if dir_symlink or (leaf_reparse and is_symlink_or_junction(src, strict_reparse=True)):
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=src,
                    filename=filename,
                    proposed_destination_path="",
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=False,
                    can_move=False,
                    conflict_reason="Security notice: symbolic links and junctions cannot be moved.",
                )
            )
            conflicts_count += 1
            continue

        # 4. Retained copy protection check
        retained_path_norm = None
        if item.retained_copy_path:
            retained_path_norm = retained_resolve_cache.get(item.retained_copy_path)
            if retained_path_norm is None:
                try:
                    retained_path_norm = str(Path(item.retained_copy_path).resolve())
                except Exception:
                    retained_path_norm = os.path.normpath(item.retained_copy_path)
                retained_resolve_cache[item.retained_copy_path] = retained_path_norm

        if retained_path_norm and src.lower() == retained_path_norm.lower():
            retained_protected_count += 1
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=src,
                    filename=filename,
                    proposed_destination_path="",
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=True,
                    can_move=False,
                    conflict_reason="Retained original protection: This file is the designated retained original copy and cannot be moved.",
                )
            )
            conflicts_count += 1
            continue

        # 5. Check file existence & stat
        if st is None or not stat_mod.S_ISREG(st.st_mode):
            entries.append(
                DuplicateReviewPreviewEntry(
                    original_path=src,
                    filename=filename,
                    proposed_destination_path="",
                    file_hash=item.expected_hash,
                    size_bytes=item.expected_size_bytes or 0,
                    size_formatted=format_size(item.expected_size_bytes or 0),
                    retained_copy_path=item.retained_copy_path,
                    is_retained_copy=False,
                    can_move=False,
                    conflict_reason="File no longer exists on disk.",
                )
            )
            conflicts_count += 1
            continue

        size = item.expected_size_bytes if item.expected_size_bytes is not None else st.st_size

        # 6. Compute O(1) safe destination in central Desktop\Duplicates folder
        dest_path = dest_allocator.allocate(filename, is_dir=False)
        eligible_moves += 1

        entries.append(
            DuplicateReviewPreviewEntry(
                original_path=src,
                filename=filename,
                proposed_destination_path=dest_path,
                file_hash=item.expected_hash,
                size_bytes=size,
                size_formatted=format_size(size),
                retained_copy_path=item.retained_copy_path,
                is_retained_copy=False,
                can_move=True,
                conflict_reason=None,
            )
        )

    return DuplicateReviewPreviewResponse(
        root_path=norm_root,
        desktop_path=str(desktop_dir),
        review_folder_path=norm_review_dir,
        review_folder_name="Duplicates",
        entries=entries,
        total_selected=len(request.selected_duplicates),
        eligible_moves_count=eligible_moves,
        conflicts_count=conflicts_count,
        retained_copies_protected=retained_protected_count,
    )


def execute_duplicate_review_plan(
    request: DuplicateReviewExecuteRequest,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
    desktop_dir_override: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    existing_session_id: Optional[str] = None,
    skip_paths_lower: Optional[Set[str]] = None,
) -> ExecuteResponse:
    """
    Executes approved duplicate file movements into `<Windows Desktop>\\Duplicates`.
    Optimized for large batches:
    - O(1) ReservedNameIndex collision prevention.
    - Bounded concurrent batch SHA-256 verification.
    - Cached & indexed retained-original verification (never walks the whole folder per file).
    - Single persistent WAL SQLite connection for fast durable per-item commits.
    - Avoids redundant double-hashing on atomic same-volume renames while still verifying size/inode.
    """
    if recent_buffer_seconds is None:
        recent_buffer_seconds = get_recent_file_buffer_seconds()

    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)

    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_dir_override)
    review_folder = validate_review_folder_name(request.review_folder_name, str(desktop_dir))
    if review_folder.lower() != "duplicates":
        raise ValueError(
            "Duplicate review destination must be the central 'Desktop\\Duplicates' folder."
        )
    norm_review_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)

    approved = request.approved_duplicates or []
    if not approved:
        raise ValueError("No duplicate files were approved to move to the Desktop Duplicates folder.")

    session_id = existing_session_id or f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    already_processed_lower: Set[str] = {_canonical_path_lower(p) for p in (skip_paths_lower or set())}

    session_meta = json.dumps(
        {
            "operation_type": "DUPLICATE_REVIEW_MOVE",
            "review_dir": norm_review_dir,
            "desktop_dir": str(desktop_dir),
        }
    )

    operation_results: List[OperationResult] = []
    completed_count = 0
    skipped_count = 0
    failed_count = 0
    processed_in_run = 0
    recent_errors: List[str] = []

    dest_allocator = ReservedNameIndex(norm_review_dir)
    verified_retained_cache: Dict[str, Optional[str]] = {}
    fallback_size_index: Optional[Dict[int, List[str]]] = None

    review_targets_set: Set[str] = set()
    for item in approved:
        src_canon = _canonical_path_lower(item.original_path)
        ret_canon = _canonical_path_lower(item.retained_copy_path) if item.retained_copy_path else None
        if ret_canon and src_canon == ret_canon:
            continue
        review_targets_set.add(src_canon)

    def _emit_dup_progress(phase_label: str) -> None:
        if progress_callback:
            progress_callback({
                "phase": "reviewing_duplicates",
                "phase_label": phase_label,
                "completed_count": completed_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
                "processed_count": completed_count + skipped_count + failed_count,
                "recent_errors": list(recent_errors[-10:]),
            })

    db_conn = get_db_connection(db_path)
    try:
        if existing_session_id:
            for pr in get_session_records(existing_session_id, db_path=db_path):
                if pr["status"] in ("COMPLETED", "ROLLED_BACK", "SKIPPED"):
                    already_processed_lower.add(_canonical_path_lower(pr["original_path"]))
                if pr["status"] in ("COMPLETED", "ROLLED_BACK"):
                    completed_count += 1
                elif pr["status"] == "SKIPPED":
                    skipped_count += 1
                elif pr["status"] == "FAILED":
                    failed_count += 1
            _persist_session_update(
                session_id=session_id,
                status="IN_PROGRESS",
                completed_count=completed_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                db_path=db_path,
                conn=db_conn,
            )
        else:
            _persist_session_create(
                session_id=session_id,
                root_path=norm_root,
                total_requested=len(approved),
                status="IN_PROGRESS",
                summary_json=session_meta,
                db_path=db_path,
                conn=db_conn,
            )

        review_dir_checked = False

        for batch_start in range(0, len(approved), _EXEC_BATCH_SIZE):
            batch_items = approved[batch_start: batch_start + _EXEC_BATCH_SIZE]

            # Stage 1: Resolve paths & pre-collect valid hashing candidates for concurrent batch hashing
            prepared: List[Tuple[Any, Optional[str], str, Optional[str]]] = []
            paths_to_hash: List[str] = []
            for item in batch_items:
                raw_src = item.original_path
                raw_err = _validate_raw_source_path(
                    raw_src,
                    "Security notice: reserved, temporary, or active download file cannot be moved.",
                )
                if raw_err:
                    prepared.append((item, None, os.path.basename(raw_src), raw_err))
                    continue

                try:
                    src = str(Path(raw_src).resolve())
                except Exception:
                    src = os.path.normpath(raw_src)

                if src.lower() in already_processed_lower:
                    continue

                filename = os.path.basename(src)
                if (
                    is_path_safe_under_root(norm_root, src)
                    and not is_path_safe_under_root(norm_review_dir, src)
                    and not is_symlink_or_junction(src, strict_reparse=True)
                    and os.path.isfile(src)
                ):
                    paths_to_hash.append(src)
                    # Also pre-warm retained original candidate once per unique path
                    if item.retained_copy_path:
                        try:
                            rc_norm = str(Path(item.retained_copy_path).resolve())
                            if (
                                item.expected_hash.lower() not in verified_retained_cache
                                and rc_norm.lower() != src.lower()
                                and is_path_safe_under_root(norm_root, rc_norm)
                                and not is_symlink_or_junction(rc_norm, strict_reparse=True)
                                and os.path.isfile(rc_norm)
                            ):
                                paths_to_hash.append(rc_norm)
                        except Exception:
                            pass
                prepared.append((item, src, filename, None))

            precomputed_hashes = _batch_prehash_files(paths_to_hash)

            # Warm verified_retained_cache using batch-hashed retained candidates
            for item, src, _fn, raw_err in prepared:
                if raw_err or not src or not item.retained_copy_path:
                    continue
                h_key = item.expected_hash.lower()
                if h_key in verified_retained_cache:
                    continue
                try:
                    rc_norm = str(Path(item.retained_copy_path).resolve())
                    if (
                        rc_norm.lower() not in review_targets_set
                        and not is_path_safe_under_root(norm_review_dir, rc_norm)
                        and is_path_safe_under_root(norm_root, rc_norm)
                        and os.path.isfile(rc_norm)
                        and not is_symlink_or_junction(rc_norm, strict_reparse=True)
                    ):
                        rc_h = precomputed_hashes.get(rc_norm)
                        if rc_h and rc_h.lower() == h_key:
                            verified_retained_cache[h_key] = rc_norm
                except Exception:
                    pass

            for item, src, filename, raw_err in prepared:
                processed_in_run += 1
                if raw_err:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, item.original_path, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED", raw_err, db_path, conn=db_conn,
                    )
                    continue

                assert src is not None

                # Revalidation 1: Root containment
                if not is_path_safe_under_root(norm_root, src):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        "Security violation: duplicate file path is outside the approved root directory.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 1b: Skip if already inside central Desktop\Duplicates
                if is_path_safe_under_root(norm_review_dir, src):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, src,
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        "File is already inside the central 'Desktop\\Duplicates' review directory.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 2: Reject symlinks and junctions
                if is_symlink_or_junction(src, strict_reparse=True):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        "Security notice: symbolic links and junctions cannot be moved.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 3: Source file existence
                if not os.path.isfile(src):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        "Source duplicate file no longer exists on disk.",
                        db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 4: Metadata verification
                try:
                    stat_res = os.stat(src, follow_symlinks=False)
                    current_size = stat_res.st_size
                    src_dev = stat_res.st_dev

                    if is_file_modified_recently(stat_res, buffer_seconds=recent_buffer_seconds):
                        skipped_count += 1
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, "",
                            "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                            "Safety buffer active: file was modified recently. Skipped to prevent corruption.",
                            db_path, file_size_bytes=current_size, conn=db_conn,
                        )
                        continue

                    if item.expected_size_bytes is not None and current_size != item.expected_size_bytes:
                        skipped_count += 1
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, "",
                            "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                            (
                                f"File size modified since scan: expected {item.expected_size_bytes} bytes, "
                                f"found {current_size} bytes. Skipped."
                            ),
                            db_path, file_size_bytes=current_size, conn=db_conn,
                        )
                        continue
                except (PermissionError, OSError) as stat_err:
                    failed_count += 1
                    err_msg = f"Access error checking source duplicate: {str(stat_err)}"
                    recent_errors.append(f"{filename}: {err_msg}")
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "FAILED",
                        err_msg, db_path, conn=db_conn,
                    )
                    continue

                # Revalidation 5: Content SHA-256 verification
                current_hash = precomputed_hashes.get(src) or hash_file_sha256(src, expected_size=current_size)
                if not current_hash:
                    failed_count += 1
                    err_msg = "Failed to compute SHA-256 digest of source duplicate file."
                    recent_errors.append(f"{filename}: {err_msg}")
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "FAILED",
                        err_msg, db_path, file_size_bytes=current_size, conn=db_conn,
                    )
                    continue

                if current_hash.lower() != item.expected_hash.lower():
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        (
                            f"Content modified since scan: SHA-256 digest mismatch. "
                            f"Expected {item.expected_hash[:8]}..., found {current_hash[:8]}... Skipped."
                        ),
                        db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                    )
                    continue

                # Revalidation 6: Strict Retained Original Invariant
                retained_norm = None
                if item.retained_copy_path:
                    try:
                        retained_norm = str(Path(item.retained_copy_path).resolve()).lower()
                    except Exception:
                        retained_norm = os.path.normpath(item.retained_copy_path).lower()

                if retained_norm and src.lower() == retained_norm:
                    review_targets_set.discard(src.lower())
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        "Retained original protection: Cannot move the designated retained original copy to review folder.",
                        db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                    )
                    continue

                # Independent verification with O(1) cache & lazy single-pass index fallback
                has_retained, _ = find_verified_retained_copy(
                    src=src,
                    current_hash=current_hash,
                    norm_root=norm_root,
                    quarantine_paths_set=review_targets_set,
                    candidate_retained_path=item.retained_copy_path,
                    expected_size=current_size,
                    norm_quarantine_dir=norm_review_dir,
                    verified_retained_cache=verified_retained_cache,
                    fallback_size_index=fallback_size_index,
                )
                if not has_retained and fallback_size_index is None:
                    fallback_size_index = _build_size_path_index(
                        norm_root, exclude_dirs_lower={norm_review_dir.lower()}
                    )
                    has_retained, _ = find_verified_retained_copy(
                        src=src,
                        current_hash=current_hash,
                        norm_root=norm_root,
                        quarantine_paths_set=review_targets_set,
                        candidate_retained_path=item.retained_copy_path,
                        expected_size=current_size,
                        norm_quarantine_dir=norm_review_dir,
                        verified_retained_cache=verified_retained_cache,
                        fallback_size_index=fallback_size_index,
                    )

                if not has_retained:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "DUPLICATE_REVIEW_MOVE", "SKIPPED",
                        (
                            f"Duplicate retention invariant: All verified copies of this duplicate group "
                            f"(hash {current_hash[:8]}...) are targeted for movement. At least one original copy must remain."
                        ),
                        db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                    )
                    continue

                # Revalidation 7: Central Desktop\Duplicates creation, symlink guard & O(1) allocation
                if not review_dir_checked:
                    os.makedirs(norm_review_dir, exist_ok=True)
                    if is_symlink_or_junction(norm_review_dir, strict_reparse=True):
                        failed_count += 1
                        err_msg = f"Security violation: central review directory '{norm_review_dir}' is a symlink or junction."
                        recent_errors.append(err_msg)
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, "",
                            "DUPLICATE_REVIEW_MOVE", "FAILED",
                            err_msg, db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                        )
                        continue
                    review_dir_checked = True

                dest_review_path = dest_allocator.allocate(filename, is_dir=False)

                try:
                    safe_move_no_overwrite(src, dest_review_path)

                    dest_stat = os.stat(dest_review_path, follow_symlinks=False)
                    if not stat_mod.S_ISREG(dest_stat.st_mode) or dest_stat.st_size != current_size:
                        raise OSError("Verification failed: destination file missing or size mismatch in Desktop\\Duplicates.")

                    # Verify SHA-256 post-move if cross-volume copy occurred; intra-volume atomic os.rename preserves exact inode
                    if dest_stat.st_dev != src_dev:
                        dest_hash = hash_file_sha256(dest_review_path, expected_size=current_size)
                        if not dest_hash or dest_hash.lower() != current_hash.lower():
                            raise OSError("Post-move integrity verification failed: SHA-256 mismatch at destination.")

                    db_record = {
                        "session_id": session_id,
                        "timestamp": now_iso,
                        "original_path": src,
                        "destination_path": dest_review_path,
                        "operation_type": "DUPLICATE_REVIEW_MOVE",
                        "file_size_bytes": current_size,
                        "sha256_hash": current_hash,
                        "status": "COMPLETED",
                        "error_message": None,
                        "rolled_back": 0,
                    }
                    try:
                        _persist_op_record(db_record, db_path=db_path, conn=db_conn)
                        completed_count += 1
                        already_processed_lower.add(src.lower())
                        operation_results.append(
                            OperationResult(
                                original_path=src,
                                destination_path=dest_review_path,
                                operation_type="DUPLICATE_REVIEW_MOVE",
                                status="COMPLETED",
                                file_size_bytes=current_size,
                                message="Moved to Desktop\\Duplicates/",
                            )
                        )
                    except Exception as log_err:
                        failed_count += 1
                        rec_op = _recover_from_log_failure(
                            dest_review_path, src, filename, log_err,
                            "DUPLICATE_REVIEW_MOVE", "Desktop review move", "duplicate",
                        )
                        recent_errors.append(rec_op.message)
                        operation_results.append(rec_op)

                except DestinationCollisionError:
                    failed_count += 1
                    err_msg = f"Destination conflict: '{filename}' collision detected in Desktop\\Duplicates."
                    recent_errors.append(err_msg)
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_review_path,
                        "DUPLICATE_REVIEW_MOVE", "FAILED",
                        err_msg, db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                    )

                except (PermissionError, OSError) as move_err:
                    failed_count += 1
                    err_msg = f"Failed to move duplicate file to Desktop\\Duplicates: {str(move_err)}"
                    recent_errors.append(f"{filename}: {err_msg}")
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, dest_review_path,
                        "DUPLICATE_REVIEW_MOVE", "FAILED",
                        err_msg, db_path, file_size_bytes=current_size, sha256_hash=current_hash, conn=db_conn,
                    )

                if processed_in_run % 50 == 0:
                    _emit_dup_progress(f"Moving duplicates to Desktop\\Duplicates ({completed_count + skipped_count + failed_count:,} / {len(approved):,})...")

            _emit_dup_progress(f"Moving duplicates to Desktop\\Duplicates ({completed_count + skipped_count + failed_count:,} / {len(approved):,})...")

        session_status = _compute_session_status(completed_count, len(approved), failed_count)
        _persist_session_update(
            session_id=session_id,
            status=session_status,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            db_path=db_path,
            conn=db_conn,
        )

        return ExecuteResponse(
            session_id=session_id,
            root_path=norm_root,
            status=session_status,
            total_requested=len(approved),
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            operations=operation_results,
            message=(
                f"Duplicate review move {session_status.lower()}: {completed_count} completed, "
                f"{skipped_count} skipped, {failed_count} failed."
            ),
        )

    finally:
        try:
            _finalize_interrupted_session(
                session_id, completed_count, skipped_count, failed_count, db_path, conn=db_conn
            )
        finally:
            try:
                db_conn.close()
            except Exception:
                pass


def _is_protected_empty_folder_path(
    norm_root: str,
    src: str,
    central_duplicates_dir: str,
    empty_section_dir: Optional[str] = None,
) -> Optional[str]:
    """
    Validates path safety for an empty folder candidate. Returns an error string if blocked.
    """
    if not is_path_safe_under_root(norm_root, src):
        return "Security violation: folder path is outside the approved root directory."

    if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(norm_root)):
        return "Safety rule: the selected root folder itself can never be moved."

    if empty_section_dir and is_path_safe_under_root(empty_section_dir, src):
        return "Folder is already inside the central 'Desktop\\Empty Section' directory."

    if is_path_safe_under_root(central_duplicates_dir, src):
        return "Folder is already inside the central 'Desktop\\Duplicates' directory."

    folder_name_lower = os.path.basename(src).lower()
    if folder_name_lower.startswith(".taskpilot_quarantine") or folder_name_lower in _PROTECTED_EMPTY_DIR_NAMES:
        return "Security notice: protected or system-managed folder cannot be moved."

    if is_symlink_or_junction(src, strict_reparse=True):
        return "Security notice: symbolic links and junctions cannot be moved."

    return None


def preview_empty_review_plan(
    request: EmptyReviewPreviewRequest,
    desktop_dir_override: Optional[str] = None,
) -> EmptyReviewPreviewResponse:
    """
    Previews exact non-overwriting destinations inside
    `<Resolved Desktop>\\Empty Section\\Empty Files\\` and `Empty Folders\\`
    without creating directories or moving anything on disk.
    """
    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)

    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_dir_override)
    central_duplicates_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)
    empty_section_dir = get_empty_section_dir(desktop_override=desktop_dir_override)
    empty_files_dir = get_empty_files_dir(desktop_override=desktop_dir_override)
    empty_folders_dir = get_empty_folders_dir(desktop_override=desktop_dir_override)

    entries: List[EmptyReviewPreviewEntry] = []
    reserved_file_dests: Set[str] = set()
    reserved_folder_dests: Set[str] = set()

    eligible_files = 0
    eligible_folders = 0
    conflicts_count = 0

    for item in (request.selected_empty_files or []):
        raw_src = item.original_path
        filename = os.path.basename(raw_src)
        raw_err = _validate_raw_source_path(
            raw_src,
            "Security notice: protected or temporary system file cannot be moved.",
        )
        if raw_err:
            entries.append(
                EmptyReviewPreviewEntry(
                    item_type="EMPTY_FILE",
                    name=filename,
                    original_path=raw_src,
                    relative_path=filename,
                    proposed_destination_path="",
                    size_bytes=0,
                    size_formatted="0 B",
                    can_move=False,
                    conflict_reason=raw_err,
                )
            )
            conflicts_count += 1
            continue

        try:
            src = str(Path(raw_src).resolve())
        except Exception:
            src = os.path.normpath(raw_src)
        filename = os.path.basename(src)
        rel_path = os.path.relpath(src, norm_root) if is_path_safe_under_root(norm_root, src) else filename

        block_reason = None
        if not is_path_safe_under_root(norm_root, src):
            block_reason = "Path escapes approved organization root."
        elif is_path_safe_under_root(empty_section_dir, src):
            block_reason = "File is already inside 'Desktop\\Empty Section'."
        elif is_path_safe_under_root(central_duplicates_dir, src):
            block_reason = "File is already inside central 'Desktop\\Duplicates'."
        elif is_symlink_or_junction(src, strict_reparse=True):
            block_reason = "Security notice: symbolic links and junctions cannot be moved."
        elif not os.path.isfile(src):
            block_reason = "File no longer exists on disk."
        else:
            st_size = os.stat(src, follow_symlinks=False).st_size
            if st_size != 0 or item.expected_size_bytes != 0:
                block_reason = f"File is no longer 0 bytes (found {st_size} bytes)."

        if block_reason:
            entries.append(
                EmptyReviewPreviewEntry(
                    item_type="EMPTY_FILE",
                    name=filename,
                    original_path=src,
                    relative_path=rel_path,
                    proposed_destination_path="",
                    size_bytes=0,
                    size_formatted="0 B",
                    can_move=False,
                    conflict_reason=block_reason,
                )
            )
            conflicts_count += 1
            continue

        dest_path = get_safe_duplicate_review_path(empty_files_dir, filename, reserved_file_dests)
        reserved_file_dests.add(dest_path)
        eligible_files += 1
        entries.append(
            EmptyReviewPreviewEntry(
                item_type="EMPTY_FILE",
                name=filename,
                original_path=src,
                relative_path=rel_path,
                proposed_destination_path=dest_path,
                size_bytes=0,
                size_formatted="0 B",
                can_move=True,
                conflict_reason=None,
            )
        )

    for folder_item in (request.selected_empty_folders or []):
        raw_src = folder_item.original_path
        folder_name = os.path.basename(raw_src)
        raw_err = _validate_raw_source_path(
            raw_src,
            "Security notice: protected directory name cannot be moved.",
        )
        if raw_err:
            entries.append(
                EmptyReviewPreviewEntry(
                    item_type="EMPTY_FOLDER",
                    name=folder_name,
                    original_path=raw_src,
                    relative_path=folder_item.relative_path or folder_name,
                    proposed_destination_path="",
                    size_bytes=0,
                    size_formatted="0 B",
                    can_move=False,
                    conflict_reason=raw_err,
                )
            )
            conflicts_count += 1
            continue

        try:
            src = str(Path(raw_src).resolve())
        except Exception:
            src = os.path.normpath(raw_src)
        folder_name = os.path.basename(src)
        rel_path = folder_item.relative_path or (
            os.path.relpath(src, norm_root) if is_path_safe_under_root(norm_root, src) else folder_name
        )

        block_reason = _is_protected_empty_folder_path(
            norm_root, src, central_duplicates_dir, empty_section_dir
        )
        if not block_reason:
            block_reason = verify_dir_truly_empty(src)

        if block_reason:
            entries.append(
                EmptyReviewPreviewEntry(
                    item_type="EMPTY_FOLDER",
                    name=folder_name,
                    original_path=src,
                    relative_path=rel_path,
                    proposed_destination_path="",
                    size_bytes=0,
                    size_formatted="0 B",
                    can_move=False,
                    conflict_reason=block_reason,
                )
            )
            conflicts_count += 1
            continue

        dest_path = get_safe_empty_folder_path(empty_folders_dir, folder_name, reserved_folder_dests)
        reserved_folder_dests.add(dest_path)
        eligible_folders += 1
        entries.append(
            EmptyReviewPreviewEntry(
                item_type="EMPTY_FOLDER",
                name=folder_name,
                original_path=src,
                relative_path=rel_path,
                proposed_destination_path=dest_path,
                size_bytes=0,
                size_formatted="0 B",
                can_move=True,
                conflict_reason=None,
            )
        )

    return EmptyReviewPreviewResponse(
        root_path=norm_root,
        desktop_path=str(desktop_dir),
        empty_section_path=empty_section_dir,
        empty_files_dir=empty_files_dir,
        empty_folders_dir=empty_folders_dir,
        entries=entries,
        total_selected=len(entries),
        eligible_files_count=eligible_files,
        eligible_folders_count=eligible_folders,
        eligible_moves_count=eligible_files + eligible_folders,
        conflicts_count=conflicts_count,
    )


def execute_empty_review_plan(
    request: EmptyReviewExecuteRequest,
    db_path: Optional[str] = None,
    recent_buffer_seconds: Optional[float] = None,
    desktop_dir_override: Optional[str] = None,
) -> ExecuteResponse:
    """
    Executes moving approved zero-byte files and genuinely empty folders into
    `<Resolved Desktop>\\Empty Section\\Empty Files\\` and `Empty Folders\\`.
    Revalidates emptiness, size (0 B), modification metadata, symlinks/junctions, and
    non-overwrite protection immediately before each move, with incremental SQLite logging.
    """
    if recent_buffer_seconds is None:
        recent_buffer_seconds = get_recent_file_buffer_seconds()

    target_dir = validate_folder_path(request.folder_path)
    norm_root = str(target_dir)

    desktop_dir = resolve_windows_desktop_path(desktop_override=desktop_dir_override)
    central_duplicates_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)
    empty_section_dir = get_empty_section_dir(desktop_override=desktop_dir_override)
    empty_files_dir = get_empty_files_dir(desktop_override=desktop_dir_override)
    empty_folders_dir = get_empty_folders_dir(desktop_override=desktop_dir_override)

    approved_files = list(request.approved_empty_files or [])
    approved_folders = list(request.approved_empty_folders or [])
    total_requested = len(approved_files) + len(approved_folders)
    if total_requested == 0:
        raise ValueError("No empty files or empty folders were approved to move.")

    # Process deepest empty folders first so both nested child & parent move cleanly and rollback in reverse order
    approved_folders.sort(key=lambda f: len(Path(f.original_path).parts), reverse=True)

    rel_paths_map = {}
    for item in approved_files:
        try:
            canon = str(Path(item.original_path).resolve())
            rel_paths_map[canon] = os.path.relpath(canon, norm_root)
        except Exception:
            pass
    for item in approved_folders:
        try:
            canon = str(Path(item.original_path).resolve())
            rel_paths_map[canon] = item.relative_path or os.path.relpath(canon, norm_root)
        except Exception:
            pass

    session_id = f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    session_meta = json.dumps(
        {
            "operation_type": "EMPTY_SECTION_MOVE",
            "review_dir": empty_section_dir,
            "empty_files_dir": empty_files_dir,
            "empty_folders_dir": empty_folders_dir,
            "desktop_dir": str(desktop_dir),
            "relative_paths": rel_paths_map,
        }
    )
    create_session(
        session_id=session_id,
        root_path=norm_root,
        total_requested=total_requested,
        status="IN_PROGRESS",
        summary_json=session_meta,
        db_path=db_path,
    )

    operation_results: List[OperationResult] = []
    completed_count = 0
    skipped_count = 0
    failed_count = 0

    reserved_files: Set[str] = set()
    reserved_folders: Set[str] = set()

    try:
        # 1. Process approved zero-byte files
        for item in approved_files:
            raw_src = item.original_path
            raw_err = _validate_raw_source_path(
                raw_src,
                "Security notice: protected or temporary system file cannot be moved.",
            )
            if raw_err:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, raw_src, "",
                    "EMPTY_FILE_MOVE", "SKIPPED", raw_err, db_path,
                )
                continue

            try:
                src = str(Path(raw_src).resolve())
            except Exception:
                src = os.path.normpath(raw_src)
            filename = os.path.basename(src)

            if not is_path_safe_under_root(norm_root, src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FILE_MOVE", "SKIPPED",
                    "Security violation: file path is outside the approved root directory.",
                    db_path,
                )
                continue

            if is_path_safe_under_root(empty_section_dir, src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, src,
                    "EMPTY_FILE_MOVE", "SKIPPED",
                    "File is already inside the 'Desktop\\Empty Section' directory.",
                    db_path,
                )
                continue

            if is_path_safe_under_root(central_duplicates_dir, src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, src,
                    "EMPTY_FILE_MOVE", "SKIPPED",
                    "File is already inside the central 'Desktop\\Duplicates' review directory.",
                    db_path,
                )
                continue

            if is_symlink_or_junction(src, strict_reparse=True):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FILE_MOVE", "SKIPPED",
                    "Security notice: symbolic links and junctions cannot be moved.",
                    db_path,
                )
                continue

            if not os.path.isfile(src):
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FILE_MOVE", "SKIPPED",
                    "Empty file no longer exists on disk.",
                    db_path,
                )
                continue

            try:
                stat_res = os.stat(src, follow_symlinks=False)
                current_size = stat_res.st_size
                if current_size != 0 or item.expected_size_bytes != 0:
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "EMPTY_FILE_MOVE", "SKIPPED",
                        f"File changed since scan: expected 0 bytes, found {current_size} bytes. Skipped.",
                        db_path, file_size_bytes=current_size,
                    )
                    continue

                if item.expected_modified_date:
                    curr_mtime_iso = datetime.fromtimestamp(stat_res.st_mtime, tz=timezone.utc).isoformat()
                    if curr_mtime_iso != item.expected_modified_date:
                        skipped_count += 1
                        _record_non_completed_op(
                            operation_results, session_id, now_iso, src, "",
                            "EMPTY_FILE_MOVE", "SKIPPED",
                            "File metadata changed since scan (modified timestamp mismatch). Skipped.",
                            db_path, file_size_bytes=current_size,
                        )
                        continue

                if is_file_modified_recently(stat_res, buffer_seconds=recent_buffer_seconds):
                    skipped_count += 1
                    _record_non_completed_op(
                        operation_results, session_id, now_iso, src, "",
                        "EMPTY_FILE_MOVE", "SKIPPED",
                        "Safety notice: file was modified within recent safety buffer. Skipped.",
                        db_path, file_size_bytes=current_size,
                    )
                    continue
            except (PermissionError, OSError) as stat_err:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FILE_MOVE", "FAILED",
                    f"Access error verifying empty file: {str(stat_err)}",
                    db_path,
                )
                continue

            os.makedirs(empty_files_dir, exist_ok=True)
            if is_symlink_or_junction(empty_section_dir, strict_reparse=True) or is_symlink_or_junction(
                empty_files_dir, strict_reparse=True
            ):
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FILE_MOVE", "FAILED",
                    "Security violation: Empty Section destination is a symlink or junction.",
                    db_path,
                )
                continue

            dest_path = get_safe_duplicate_review_path(empty_files_dir, filename, reserved_files)
            reserved_files.add(dest_path)

            try:
                safe_move_no_overwrite(src, dest_path)
                if not os.path.isfile(dest_path) or os.stat(dest_path, follow_symlinks=False).st_size != 0:
                    raise OSError("Post-move verification failed: destination file size is not 0 bytes.")

                db_record = {
                    "session_id": session_id,
                    "timestamp": now_iso,
                    "original_path": src,
                    "destination_path": dest_path,
                    "operation_type": "EMPTY_FILE_MOVE",
                    "file_size_bytes": 0,
                    "sha256_hash": EMPTY_FILE_SHA256,
                    "status": "COMPLETED",
                    "error_message": None,
                    "rolled_back": 0,
                }
                try:
                    save_operation_record(db_record, db_path=db_path)
                    completed_count += 1
                    operation_results.append(
                        OperationResult(
                            original_path=src,
                            destination_path=dest_path,
                            operation_type="EMPTY_FILE_MOVE",
                            status="COMPLETED",
                            file_size_bytes=0,
                            message="Moved to Desktop\\Empty Section\\Empty Files/",
                        )
                    )
                except Exception as log_err:
                    failed_count += 1
                    operation_results.append(
                        _recover_from_log_failure(
                            dest_path, src, filename, log_err,
                            "EMPTY_FILE_MOVE", "Empty file move", "empty file",
                        )
                    )
            except DestinationCollisionError:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_path,
                    "EMPTY_FILE_MOVE", "FAILED",
                    f"Destination conflict: '{filename}' collision detected in Empty Files/.",
                    db_path,
                )
            except (PermissionError, OSError) as move_err:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_path,
                    "EMPTY_FILE_MOVE", "FAILED",
                    f"Failed to move empty file: {str(move_err)}",
                    db_path,
                )

        # 2. Process approved empty folders (deepest-first)
        for folder_item in approved_folders:
            raw_src = folder_item.original_path
            raw_err = _validate_raw_source_path(
                raw_src,
                "Security notice: protected directory name cannot be moved.",
            )
            if raw_err:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, raw_src, "",
                    "EMPTY_FOLDER_MOVE", "SKIPPED", raw_err, db_path,
                )
                continue

            try:
                src = str(Path(raw_src).resolve())
            except Exception:
                src = os.path.normpath(raw_src)
            folder_name = os.path.basename(src)

            block_reason = _is_protected_empty_folder_path(
                norm_root, src, central_duplicates_dir, empty_section_dir
            )
            if not block_reason:
                block_reason = verify_dir_truly_empty(src)

            if block_reason:
                skipped_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FOLDER_MOVE", "SKIPPED", block_reason, db_path,
                )
                continue

            os.makedirs(empty_folders_dir, exist_ok=True)
            if is_symlink_or_junction(empty_section_dir, strict_reparse=True) or is_symlink_or_junction(
                empty_folders_dir, strict_reparse=True
            ):
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, "",
                    "EMPTY_FOLDER_MOVE", "FAILED",
                    "Security violation: Empty Folders destination is a symlink or junction.",
                    db_path,
                )
                continue

            dest_dir = get_safe_empty_folder_path(empty_folders_dir, folder_name, reserved_folders)
            reserved_folders.add(dest_dir)

            try:
                safe_move_dir_no_overwrite(src, dest_dir)
                if not os.path.isdir(dest_dir):
                    raise OSError("Post-move verification failed: destination folder not found.")

                db_record = {
                    "session_id": session_id,
                    "timestamp": now_iso,
                    "original_path": src,
                    "destination_path": dest_dir,
                    "operation_type": "EMPTY_FOLDER_MOVE",
                    "file_size_bytes": 0,
                    "sha256_hash": None,
                    "status": "COMPLETED",
                    "error_message": None,
                    "rolled_back": 0,
                }
                try:
                    save_operation_record(db_record, db_path=db_path)
                    completed_count += 1
                    operation_results.append(
                        OperationResult(
                            original_path=src,
                            destination_path=dest_dir,
                            operation_type="EMPTY_FOLDER_MOVE",
                            status="COMPLETED",
                            file_size_bytes=0,
                            message="Moved to Desktop\\Empty Section\\Empty Folders/",
                        )
                    )
                except Exception as log_err:
                    failed_count += 1
                    recovery_msg = ""
                    try:
                        safe_move_dir_no_overwrite(dest_dir, src)
                        recovery_msg = f"Safe recovery succeeded: restored empty folder '{folder_name}'."
                    except Exception as rec_err:
                        recovery_msg = f"Recovery failed ({str(rec_err)}); folder remains at '{dest_dir}'."
                    operation_results.append(
                        OperationResult(
                            original_path=src,
                            destination_path=dest_dir,
                            operation_type="EMPTY_FOLDER_MOVE",
                            status="FAILED",
                            message=f"Transaction logging failed ({str(log_err)}). {recovery_msg}",
                        )
                    )
            except DestinationCollisionError:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_dir,
                    "EMPTY_FOLDER_MOVE", "FAILED",
                    f"Destination conflict: folder '{folder_name}' collision detected in Empty Folders/.",
                    db_path,
                )
            except (PermissionError, OSError, ValueError) as move_err:
                failed_count += 1
                _record_non_completed_op(
                    operation_results, session_id, now_iso, src, dest_dir,
                    "EMPTY_FOLDER_MOVE", "FAILED",
                    f"Failed to move empty folder: {str(move_err)}",
                    db_path,
                )

        session_status = _compute_session_status(completed_count, total_requested, failed_count)
        update_session_status(
            session_id=session_id,
            status=session_status,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            db_path=db_path,
        )

        return ExecuteResponse(
            session_id=session_id,
            root_path=norm_root,
            status=session_status,
            total_requested=total_requested,
            completed_count=completed_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            operations=operation_results,
            message=(
                f"Empty Section move {session_status.lower()}: {completed_count} completed, "
                f"{skipped_count} skipped, {failed_count} failed."
            ),
        )
    finally:
        _finalize_interrupted_session(session_id, completed_count, skipped_count, failed_count, db_path)


def preview_quarantine_recovery_plan(
    session_id: str,
    db_path: Optional[str] = None,
    desktop_dir_override: Optional[str] = None,
    sample_limit: int = 50,
) -> QuarantineRecoveryPreviewResponse:
    """
    Strictly read-only recovery analyzer for legacy QUARANTINE_MOVE files (e.g. from an
    interrupted session). Verifies each quarantined file's existence, current SHA-256 against
    recorded hash, and whether a verified retained original copy still exists outside quarantine,
    calculating safe non-overwriting target paths in `<Desktop>\\Duplicates`.
    Never moves, deletes, or mutates any files or database records.
    """
    session = get_session(session_id, db_path=db_path)
    if not session:
        raise ValueError(f"Session '{session_id}' not found.")

    norm_root = str(Path(session["root_path"]).resolve())
    records = get_session_records(session_id, db_path=db_path)
    quar_records = [
        r for r in records
        if r["operation_type"] == "QUARANTINE_MOVE"
        and r["status"] == "COMPLETED"
        and not r["rolled_back"]
    ]

    desktop_dups_dir = get_central_duplicates_dir(desktop_override=desktop_dir_override)
    dest_allocator = ReservedNameIndex(desktop_dups_dir)

    quarantine_dir = ""
    if quar_records:
        quarantine_dir = os.path.dirname(quar_records[0]["destination_path"])
    else:
        quarantine_dir = os.path.join(norm_root, ".TaskPilot_Quarantine")

    # Build a single-pass size index across norm_root (excluding .TaskPilot_Quarantine & Desktop\Duplicates)
    exclude_dirs = {desktop_dups_dir.lower()}
    if quarantine_dir:
        exclude_dirs.add(os.path.abspath(quarantine_dir).lower())
    size_index = _build_size_path_index(norm_root, exclude_dirs_lower=exclude_dirs)

    # Pre-hash quarantined files and candidate size-matched non-quarantine files concurrently
    q_paths = [r["destination_path"] for r in quar_records if r.get("destination_path") and os.path.isfile(r["destination_path"])]
    q_hashes = _batch_prehash_files(q_paths)

    eligible_count = 0
    changed_count = 0
    missing_count = 0
    unretained_count = 0
    sample_eligible: List[QuarantineRecoveryEntry] = []
    sample_blocked: List[QuarantineRecoveryEntry] = []

    # Cache retained hash lookups: (size_bytes, hash_lower) -> verified path or None
    verified_retained_by_hash: Dict[str, Optional[str]] = {}
    cand_hash_cache: Dict[str, Optional[str]] = {}

    # Batch-hash all unique size-matched candidates for quarantined files that passed integrity
    candidate_paths_needed: List[str] = []
    seen_cands: Set[str] = set()
    needed_sizes = {r["file_size_bytes"] for r in quar_records if r.get("file_size_bytes", 0) > 0}
    for sz in needed_sizes:
        for cand_p in size_index.get(sz, ()):
            if cand_p not in seen_cands:
                seen_cands.add(cand_p)
                candidate_paths_needed.append(cand_p)
    cand_hash_cache = _batch_prehash_files(candidate_paths_needed)

    for sz in needed_sizes:
        for cand_p in size_index.get(sz, ()):
            ch = cand_hash_cache.get(cand_p)
            if ch:
                verified_retained_by_hash.setdefault(ch.lower(), cand_p)

    for r in quar_records:
        orig = r["original_path"]
        qpath = r["destination_path"]
        fname = os.path.basename(qpath or orig)
        rec_hash = (r.get("sha256_hash") or "").lower()
        fsize = r.get("file_size_bytes") or 0

        if not qpath or not os.path.isfile(qpath):
            missing_count += 1
            if len(sample_blocked) < sample_limit:
                sample_blocked.append(
                    QuarantineRecoveryEntry(
                        original_path=orig,
                        quarantined_path=qpath or "",
                        filename=fname,
                        recorded_hash=rec_hash or None,
                        current_hash=None,
                        file_size_bytes=fsize,
                        recovery_status="MISSING",
                        reason="File is no longer present in .TaskPilot_Quarantine.",
                    )
                )
            continue

        cur_hash = (q_hashes.get(qpath) or hash_file_sha256(qpath) or "").lower()
        if rec_hash and cur_hash != rec_hash:
            changed_count += 1
            if len(sample_blocked) < sample_limit:
                sample_blocked.append(
                    QuarantineRecoveryEntry(
                        original_path=orig,
                        quarantined_path=qpath,
                        filename=fname,
                        recorded_hash=rec_hash,
                        current_hash=cur_hash or None,
                        file_size_bytes=fsize,
                        recovery_status="CHANGED_ON_DISK",
                        reason="SHA-256 mismatch: file changed since quarantine.",
                    )
                )
            continue

        # Also cover 0-byte edge case via size_index if needed
        retained_match = verified_retained_by_hash.get(cur_hash)
        if not retained_match and fsize == 0:
            zero_cands = size_index.get(0, [])
            if zero_cands:
                retained_match = zero_cands[0]

        if not retained_match:
            unretained_count += 1
            if len(sample_blocked) < sample_limit:
                sample_blocked.append(
                    QuarantineRecoveryEntry(
                        original_path=orig,
                        quarantined_path=qpath,
                        filename=fname,
                        recorded_hash=rec_hash or cur_hash,
                        current_hash=cur_hash,
                        file_size_bytes=fsize,
                        recovery_status="NO_RETAINED_COPY",
                        reason="No verified retained duplicate copy found outside .TaskPilot_Quarantine.",
                    )
                )
            continue

        proposed_dest = dest_allocator.allocate(fname, is_dir=False)
        eligible_count += 1
        if len(sample_eligible) < sample_limit:
            sample_eligible.append(
                QuarantineRecoveryEntry(
                    original_path=orig,
                    quarantined_path=qpath,
                    filename=fname,
                    recorded_hash=rec_hash or cur_hash,
                    current_hash=cur_hash,
                    file_size_bytes=fsize,
                    verified_retained_path=retained_match,
                    proposed_desktop_path=proposed_dest,
                    recovery_status="ELIGIBLE_DESKTOP_DUPLICATE",
                    reason="Verified SHA-256 match and retained original confirmed outside quarantine.",
                )
            )

    return QuarantineRecoveryPreviewResponse(
        session_id=session_id,
        root_path=norm_root,
        quarantine_dir=quarantine_dir,
        target_desktop_duplicates_dir=desktop_dups_dir,
        total_quarantined_records=len(quar_records),
        eligible_count=eligible_count,
        changed_count=changed_count,
        missing_count=missing_count,
        unretained_count=unretained_count,
        sample_eligible=sample_eligible,
        sample_blocked=sample_blocked,
        message=(
            f"Quarantine recovery preview ready: {eligible_count} of {len(quar_records)} files "
            f"verified safe to transfer to Desktop\\Duplicates ({changed_count} changed, "
            f"{missing_count} missing, {unretained_count} without confirmed retained copy)."
        ),
    )
