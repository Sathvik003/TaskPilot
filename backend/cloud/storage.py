"""
Phase 3 — private per-user, per-job temporary storage.

Layout:  <storage_root>/<user_id>/<job_id>/{input,output}/...

- Folder names come only from server-issued ids (UUIDs), never from the client.
- Client file names / relative paths are sanitized into safe relative paths; anything
  that could escape the job folder (.., drive letters, absolute paths, device names,
  control characters, alternate data streams) is refused.
- Uploads stream to a temporary file and are counted while they arrive: the per-file and
  per-job limits stop the write as soon as they are exceeded, and the partial file is
  deleted. Only complete files are renamed into place.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import AsyncIterator, Tuple

INPUT = "input"
OUTPUT = "output"

_MAX_SEGMENT = 120
_MAX_DEPTH = 12
_MAX_REL_LEN = 400
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class UploadRejected(ValueError):
    """The upload breaks a rule (name, size, type). `status` is the HTTP status to use."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _check_id(value: str) -> str:
    v = str(value).lower()
    if not _UUID_RE.match(v):
        raise ValueError("invalid storage id")
    return v


def sanitize_rel_path(raw: str) -> str:
    """A client-supplied file name or relative path ('Photos/2024/a.jpg') as a safe,
    normalized POSIX relative path. Raises UploadRejected when it cannot be made safe."""
    if not isinstance(raw, str) or not raw.strip():
        raise UploadRejected("A file name is required.")
    text = raw.strip().replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("//"):
        raise UploadRejected("Absolute paths are not accepted.")
    parts = []
    for seg in text.split("/"):
        seg = seg.strip()
        if seg in ("", "."):
            continue
        if seg == "..":
            raise UploadRejected("Relative path may not leave the upload folder.")
        if _BAD_CHARS.search(seg):
            raise UploadRejected("File names may not contain control or reserved characters.")
        seg = seg.rstrip(". ")
        if not seg:
            raise UploadRejected("Invalid file name.")
        if seg.split(".")[0].upper() in _WINDOWS_RESERVED:
            raise UploadRejected("Reserved device names are not accepted.")
        if len(seg) > _MAX_SEGMENT:
            raise UploadRejected("File or folder name is too long.")
        parts.append(seg)
    if not parts:
        raise UploadRejected("A file name is required.")
    if len(parts) > _MAX_DEPTH:
        raise UploadRejected("Folder structure is too deep.")
    rel = "/".join(parts)
    if len(rel) > _MAX_REL_LEN:
        raise UploadRejected("Relative path is too long.")
    return rel


class JobStorage:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def job_dir(self, user_id: str, job_id: str) -> Path:
        return self.root / _check_id(user_id) / _check_id(job_id)

    def area(self, user_id: str, job_id: str, which: str) -> Path:
        if which not in (INPUT, OUTPUT):
            raise ValueError("unknown storage area")
        return self.job_dir(user_id, job_id) / which

    def ensure_job(self, user_id: str, job_id: str) -> None:
        for which in (INPUT, OUTPUT):
            self.area(user_id, job_id, which).mkdir(parents=True, exist_ok=True)

    def resolve_key(self, user_id: str, job_id: str, storage_key: str) -> Path:
        """Absolute path of a stored file; the key must stay inside the job folder."""
        base = self.job_dir(user_id, job_id).resolve()
        target = (base / PurePosixPath(storage_key)).resolve()
        if base != target and base not in target.parents:
            raise ValueError("storage key escapes the job folder")
        return target

    def key_for(self, user_id: str, job_id: str, path: Path) -> str:
        base = self.job_dir(user_id, job_id).resolve()
        rel = Path(path).resolve().relative_to(base)
        return rel.as_posix()

    async def write_stream(
        self,
        user_id: str,
        job_id: str,
        rel_path: str,
        chunks: AsyncIterator[bytes],
        *,
        max_file_bytes: int,
        remaining_batch_bytes: int,
    ) -> Tuple[str, int, str]:
        """Streams an upload into input/<rel_path>. Returns (storage_key, size, sha256).
        The limits are enforced while the bytes arrive; a refused upload leaves nothing."""
        dest = self.area(user_id, job_id, INPUT) / PurePosixPath(rel_path)
        self.resolve_key(user_id, job_id, f"{INPUT}/{rel_path}")  # containment check
        if dest.exists():
            raise UploadRejected("A file with this name was already uploaded to this job.", status=409)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.parent / f".upload-{uuid.uuid4().hex}.part"
        digest = hashlib.sha256()
        size = 0
        limit = min(max_file_bytes, remaining_batch_bytes)
        try:
            with open(part, "xb") as fh:
                async for chunk in chunks:
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_file_bytes:
                        raise UploadRejected(f"Each file must be at most {max_file_bytes // (1024 * 1024)} MB.", status=413)
                    if size > limit:
                        raise UploadRejected("This upload would exceed the batch size limit.", status=413)
                    digest.update(chunk)
                    fh.write(chunk)
            os.replace(part, dest)
        except BaseException:
            try:
                part.unlink()
            except FileNotFoundError:
                pass
            raise
        return f"{INPUT}/{rel_path}", size, digest.hexdigest()

    def ensure_input_dir(self, user_id: str, job_id: str, rel_path: str) -> bool:
        """Creates input/<rel_path> as a directory (a folder the browser reported, so empty
        folders can be detected). rel_path must already be sanitized. Returns False when a
        file already occupies that path or one of its parents."""
        self.resolve_key(user_id, job_id, f"{INPUT}/{rel_path}")  # containment check
        base = self.area(user_id, job_id, INPUT)
        target = base / PurePosixPath(rel_path)
        probe = base
        for part in PurePosixPath(rel_path).parts:
            probe = probe / part
            if probe.exists() and not probe.is_dir():
                return False
        target.mkdir(parents=True, exist_ok=True)
        return True

    def count_input_dirs(self, user_id: str, job_id: str) -> int:
        base = self.area(user_id, job_id, INPUT)
        if not base.exists():
            return 0
        return sum(len(dirs) for _, dirs, _ in os.walk(base))

    def purge_job(self, user_id: str, job_id: str) -> None:
        path = self.job_dir(user_id, job_id)
        if path.exists():
            shutil.rmtree(path, ignore_errors=False)
        user_dir = path.parent
        try:
            user_dir.rmdir()  # only if empty
        except OSError:
            pass

    def clear_area(self, user_id: str, job_id: str, which: str) -> None:
        path = self.area(user_id, job_id, which)
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True, exist_ok=True)

    def orphan_job_dirs(self, live: set) -> list:
        """Job folders on disk with no live job record (e.g. after a crash)."""
        out = []
        if not self.root.exists():
            return out
        for user_dir in self.root.iterdir():
            if not user_dir.is_dir() or not _UUID_RE.match(user_dir.name):
                continue
            for job_dir in user_dir.iterdir():
                if job_dir.is_dir() and _UUID_RE.match(job_dir.name) and (user_dir.name, job_dir.name) not in live:
                    out.append((user_dir.name, job_dir.name))
        return out
