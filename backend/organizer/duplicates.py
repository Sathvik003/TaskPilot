"""
TaskPilot File Organizer - Duplicate Detection Module
-----------------------------------------------------
Identifies duplicate files using SHA-256 cryptographic hashes:
1. Size-pre-filtering: Groups files by exact byte size; only sizes with >= 2 files are hashed.
2. Chunked hashing: Reads files in 64KB chunks to maintain low memory consumption.
3. Content-based: Duplicates are identified by hash only, not filename or extension.
4. Strict safety: Handles inaccessible files, symlinks, and files changing during read gracefully.
5. Non-destructive: Proposes a recommended retained copy without deleting or modifying any file.
"""

import os
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Callable, Any
from collections import defaultdict

from .utils import format_size, is_unsafe_or_system_file, get_central_duplicates_dir
from .schemas import ScannedFile, DuplicateFile, DuplicateGroup, DuplicateSummary


CHUNK_SIZE = 65536  # 64 KB read buffer
DEFAULT_HASH_WORKERS = min(8, max(2, os.cpu_count() or 4))
CONCURRENT_HASH_THRESHOLD = 16


def hash_file_sha256(file_path: str, expected_size: Optional[int] = None) -> Optional[str]:
    """
    Computes the SHA-256 hash of a file in 64KB chunks.
    Returns the hexadecimal hash string, or None if the file is inaccessible
    or modified during hashing.
    """
    try:
        stat_before = os.stat(file_path, follow_symlinks=False)
        # Check for symbolic link / junction / reparse tag
        is_reparse = getattr(stat_before, "st_reparse_tag", 0) != 0 or bool(
            getattr(stat_before, "st_file_attributes", 0) & 0x0400
        )
        if is_reparse:
            return None

        if expected_size is not None and stat_before.st_size != expected_size:
            return None

        hasher = hashlib.sha256()
        bytes_read = 0

        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                bytes_read += len(chunk)

            # Verification: ensure exact expected bytes read and EOF reached
            if bytes_read != stat_before.st_size:
                return None
            if f.read(1) != b"":
                return None

        return hasher.hexdigest()

    except (PermissionError, FileNotFoundError, OSError):
        return None
    except Exception:
        return None


def hash_file_prefix(
    file_path: str,
    prefix_bytes: int = CHUNK_SIZE,
    expected_size: Optional[int] = None,
) -> Optional[str]:
    """
    Computes SHA-256 hash of the initial prefix bytes (default 64KB) of a file.
    Used for fast pre-filtering before reading entire large candidate files.
    Returns hexadecimal hash of prefix, or None if inaccessible or invalid.
    """
    try:
        stat_before = os.stat(file_path, follow_symlinks=False)
        is_reparse = getattr(stat_before, "st_reparse_tag", 0) != 0 or bool(
            getattr(stat_before, "st_file_attributes", 0) & 0x0400
        )
        if is_reparse:
            return None

        if expected_size is not None and stat_before.st_size != expected_size:
            return None

        with open(file_path, "rb") as f:
            chunk = f.read(prefix_bytes)

        return hashlib.sha256(chunk).hexdigest()
    except (PermissionError, FileNotFoundError, OSError):
        return None
    except Exception:
        return None


def select_suggested_retained_file(files: List[ScannedFile]) -> Tuple[str, str]:
    """
    Picks a single recommended file to retain from a duplicate group.
    Strategy:
    1. Shallowest directory depth (fewest path separators)
    2. Earliest modified date (original creation/modification)
    3. Shortest filename
    Returns (suggested_path, reason_string).
    """
    if not files:
        return "", ""

    def sort_key(f: ScannedFile):
        # Count path segments (shallowest first)
        norm_p = os.path.normpath(f.path)
        depth = norm_p.count(os.sep)
        # Modified date (earliest first)
        mtime = f.modified_date or ""
        # Filename length (cleaner/shorter first)
        name_len = len(f.name)
        return (depth, mtime, name_len, f.path)

    sorted_files = sorted(files, key=sort_key)
    best = sorted_files[0]
    reason = (
        "Recommendation only: This copy is located in the shallowest folder "
        "and has the earliest timestamp."
    )
    return best.path, reason


def _hash_candidates_bounded(
    candidates: List[ScannedFile],
    hash_fn: Callable[[str, int], Optional[str]],
    executor: Optional[ThreadPoolExecutor],
    on_hashed: Optional[Callable[[int], None]] = None,
) -> Tuple[List[Tuple[ScannedFile, Optional[str]]], int]:
    """
    Hashes candidate files sequentially (for small batches) or via a bounded ThreadPoolExecutor.
    Returns (list of (ScannedFile, hex_hash), unreadable_count).
    """
    results: List[Tuple[ScannedFile, Optional[str]]] = []
    unreadable = 0

    if executor is None:
        for idx, f in enumerate(candidates, 1):
            h = hash_fn(f.path, f.size_bytes)
            results.append((f, h))
            if h is None:
                unreadable += 1
            if on_hashed and (idx % 100 == 0 or idx == len(candidates)):
                on_hashed(idx)
        return results, unreadable

    future_to_file = {executor.submit(hash_fn, f.path, f.size_bytes): f for f in candidates}
    done_count = 0
    for fut in as_completed(future_to_file):
        f = future_to_file[fut]
        done_count += 1
        try:
            h = fut.result()
        except Exception:
            h = None
        results.append((f, h))
        if h is None:
            unreadable += 1
        if on_hashed and (done_count % 100 == 0 or done_count == len(candidates)):
            on_hashed(done_count)
    return results, unreadable


def find_duplicates(
    files: List[ScannedFile],
    scan_root: Optional[str] = None,
    exclude_empty_files: bool = True,
    max_workers: Optional[int] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> DuplicateSummary:
    """
    Finds duplicate files from a list of scanned files completely independently of
    normal organization eligibility (installers, shortcuts, unorganized/unrecognized
    extensions all participate as long as readable).
    - Excludes zero-byte (empty) files by default (handled by Empty Section).
    - Pre-filters by exact byte size, then 64KB prefix hash, then full chunked SHA-256.
    - Uses bounded ThreadPoolExecutor concurrency for large candidate sets.
    """
    try:
        normalized_root = str(Path(scan_root).resolve()).lower() if scan_root else None
    except Exception:
        normalized_root = os.path.normpath(scan_root).lower() if scan_root else None

    # Step 1: Pre-filter by size (independent of can_organize)
    size_groups: Dict[int, List[ScannedFile]] = defaultdict(list)
    excluded_empty_files_count = 0
    participating_files_count = 0
    unreadable_files_count = 0

    for f in files:
        if is_unsafe_or_system_file(f.name):
            continue

        if exclude_empty_files and f.size_bytes <= 0:
            excluded_empty_files_count += 1
            continue

        if not getattr(f, "can_detect_duplicates", True):
            continue

        if normalized_root:
            p_lower = f.path.lower()
            if not p_lower.startswith(normalized_root):
                try:
                    file_norm = str(Path(f.path).resolve()).lower()
                except Exception:
                    file_norm = os.path.normpath(f.path).lower()
                if not file_norm.startswith(normalized_root):
                    continue

        participating_files_count += 1
        size_groups[f.size_bytes].append(f)

    # Identify all multi-file size groups
    candidate_sizes = [
        (size_bytes, c_files)
        for size_bytes, c_files in sorted(size_groups.items(), key=lambda x: x[0], reverse=True)
        if len(c_files) >= 2
    ]

    prefix_stage_files: List[ScannedFile] = []
    small_stage_batches: List[Tuple[int, List[ScannedFile]]] = []
    for size_bytes, c_files in candidate_sizes:
        if size_bytes > CHUNK_SIZE:
            prefix_stage_files.extend(c_files)
        else:
            small_stage_batches.append((size_bytes, c_files))

    total_candidates = sum(len(c_files) for _, c_files in candidate_sizes)
    worker_count = max_workers or DEFAULT_HASH_WORKERS
    use_pool = worker_count > 1 and total_candidates >= CONCURRENT_HASH_THRESHOLD

    if progress_callback:
        progress_callback({
            "phase": "hashing_duplicates",
            "candidate_duplicate_files": total_candidates,
            "hashed_files": 0,
            "duplicate_groups_found": 0,
        })

    duplicate_groups: List[DuplicateGroup] = []
    group_counter = 1
    total_duplicate_files_count = 0
    total_redundant_copies = 0
    total_reclaimable_bytes = 0

    executor: Optional[ThreadPoolExecutor] = (
        ThreadPoolExecutor(max_workers=worker_count) if use_pool else None
    )
    hashed_so_far = 0

    try:
        # Stage 2a: Prefix hash pre-filter for files > CHUNK_SIZE
        full_hash_batches: List[Tuple[int, List[ScannedFile]]] = list(small_stage_batches)
        if prefix_stage_files:
            prefix_results, prefix_unreadable = _hash_candidates_bounded(
                prefix_stage_files,
                lambda p, sz: hash_file_prefix(p, prefix_bytes=CHUNK_SIZE, expected_size=sz),
                executor,
            )
            unreadable_files_count += prefix_unreadable
            prefix_buckets: Dict[Tuple[int, str], List[ScannedFile]] = defaultdict(list)
            for f, p_hash in prefix_results:
                if p_hash:
                    prefix_buckets[(f.size_bytes, p_hash)].append(f)
            for (sz, _p_hash), p_files in prefix_buckets.items():
                if len(p_files) >= 2:
                    full_hash_batches.append((sz, p_files))

        # Sort full-hash batches largest size descending for deterministic output
        full_hash_batches.sort(key=lambda pair: pair[0], reverse=True)
        all_full_targets: List[ScannedFile] = []
        for _sz, batch in full_hash_batches:
            all_full_targets.extend(batch)

        if all_full_targets:
            def _report_full_progress(done_in_batch: int) -> None:
                if progress_callback:
                    progress_callback({
                        "phase": "hashing_duplicates",
                        "candidate_duplicate_files": total_candidates,
                        "hashed_files": min(total_candidates, hashed_so_far + done_in_batch),
                        "duplicate_groups_found": len(duplicate_groups),
                    })

            full_results, full_unreadable = _hash_candidates_bounded(
                all_full_targets,
                lambda p, sz: hash_file_sha256(p, expected_size=sz),
                executor,
                on_hashed=_report_full_progress if progress_callback else None,
            )
            unreadable_files_count += full_unreadable
            hashed_so_far += len(all_full_targets)

            # Group verified full SHA-256 matches by (size_bytes, sha256_hash)
            hash_buckets: Dict[Tuple[int, str], List[ScannedFile]] = defaultdict(list)
            for f, f_hash in full_results:
                if f_hash:
                    hash_buckets[(f.size_bytes, f_hash)].append(f)

            for (size_bytes, f_hash), dup_files in sorted(
                hash_buckets.items(), key=lambda kv: (-kv[0][0], kv[0][1])
            ):
                if len(dup_files) < 2:
                    continue

                copy_count = len(dup_files)
                redundant_copies = copy_count - 1
                reclaimable_bytes = redundant_copies * size_bytes
                total_group_size = copy_count * size_bytes

                suggested_path, rec_reason = select_suggested_retained_file(dup_files)

                group_files: List[DuplicateFile] = []
                for df in dup_files:
                    is_suggested = (df.path == suggested_path)
                    group_files.append(
                        DuplicateFile(
                            name=df.name,
                            path=df.path,
                            extension=df.extension,
                            size_bytes=df.size_bytes,
                            size_formatted=df.size_formatted,
                            modified_date=df.modified_date,
                            category=df.category,
                            is_suggested_retained=is_suggested,
                        )
                    )

                group_files.sort(key=lambda x: (not x.is_suggested_retained, x.path))

                duplicate_groups.append(
                    DuplicateGroup(
                        group_id=f"dup-{group_counter}",
                        file_hash=f_hash,
                        file_size_bytes=size_bytes,
                        file_size_formatted=format_size(size_bytes),
                        copy_count=copy_count,
                        total_group_size_bytes=total_group_size,
                        total_group_size_formatted=format_size(total_group_size),
                        reclaimable_size_bytes=reclaimable_bytes,
                        reclaimable_size_formatted=format_size(reclaimable_bytes),
                        suggested_retained_path=suggested_path,
                        recommendation_reason=rec_reason,
                        files=group_files,
                    )
                )

                group_counter += 1
                total_duplicate_files_count += copy_count
                total_redundant_copies += redundant_copies
                total_reclaimable_bytes += reclaimable_bytes
    finally:
        if executor is not None:
            executor.shutdown(wait=True)

    try:
        central_dup_path = get_central_duplicates_dir()
    except Exception:
        central_dup_path = None

    if progress_callback:
        progress_callback({
            "phase": "hashing_duplicates",
            "candidate_duplicate_files": total_candidates,
            "hashed_files": total_candidates,
            "duplicate_groups_found": len(duplicate_groups),
        })

    return DuplicateSummary(
        total_duplicate_files=total_duplicate_files_count,
        total_duplicate_groups=len(duplicate_groups),
        redundant_copies_count=total_redundant_copies,
        total_reclaimable_bytes=total_reclaimable_bytes,
        total_reclaimable_formatted=format_size(total_reclaimable_bytes),
        excluded_empty_files_count=excluded_empty_files_count,
        participating_files_count=participating_files_count,
        unreadable_files_count=unreadable_files_count,
        central_duplicates_path=central_dup_path,
        groups=duplicate_groups,
    )
