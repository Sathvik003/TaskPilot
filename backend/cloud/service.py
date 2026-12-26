"""
Phase 3 — cloud job lifecycle.

Organizer job:  UPLOADING -> ANALYZING -> READY -> EXPORTING -> COMPLETED (re-export: READY/COMPLETED)
Converter job:  UPLOADING -> PROCESSING -> COMPLETED | PARTIAL | FAILED
Any job:        -> EXPIRED (TTL sweep) | DELETED (user) ; files are removed, the record stays.

The owner is fixed when the job is created (the authenticated user of that request) and
every later call passes the caller's user id down to the repository, which matches it in
SQL. Workers run in background threads and receive the owner explicitly.

The organizer and converter engines are the desktop ones, run on the job's private copy
of the uploaded files: the organizer scan never moves anything (the "execution" is an
organized ZIP), and the converter writes only into the job's output folder. Nothing in
this module touches the desktop SQLite databases or any user folder.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
import time
import zipfile
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Set

from .config import CloudSettings
from .repository import CloudJobRepository
from .storage import INPUT, OUTPUT, JobStorage, UploadRejected, sanitize_rel_path

log = logging.getLogger("taskpilot.cloud")

ORGANIZER = "organizer"
CONVERTER = "converter"
KINDS = (ORGANIZER, CONVERTER)

TERMINAL_GONE = ("EXPIRED", "DELETED")

# What the user is told when one file fails, by failure category (cloud/convert_child.py).
# Never the exception text: it can quote server paths or file contents.
CONVERSION_ERROR_MESSAGES = {
    "timeout": "This file took too long to convert. Try a smaller file, or split it into parts.",
    "memory": "This file needs more memory than the converter has. Try a smaller or simpler file.",
    "too_large": "The converted file would be too large. Try a smaller file.",
    "protected": "This file is password-protected. Remove the password and try again.",
    "unsupported": "This file can't be converted to the chosen format.",
    "failed": "This file could not be converted. It may be damaged or use features the converter doesn't support.",
}
# Inspection results kept per job (by the exact set of uploaded files), so choosing a
# format and starting the conversion do not parse every file again.
_INSPECTION_CACHE_SIZE = 32
_ABS_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|/(?:tmp|var|home|app|opt|usr|root|srv|mnt|proc|etc)/)\S*")


# Organizer exports. "all" is the original combined export (every uploaded file, approved
# ones moved); the others belong to one page each and hold only that page's approvals.
EXPORT_SCOPES = {
    "all": ("moves", "duplicates", "empty_files", "empty_folders"),
    "organize": ("moves",),
    "duplicates": ("duplicates",),
    "empty": ("empty_files", "empty_folders"),
}
EXPORT_SCOPE_LABELS = {
    "all": "organizer approvals",
    "organize": "approved organization moves",
    "duplicates": "selected duplicate copies",
    "empty": "selected empty files and folders",
}
EXPORT_ZIP_NAMES = {
    "all": "TaskPilot-organized.zip",
    "organize": "TaskPilot-organized.zip",
    "duplicates": "TaskPilot-duplicates.zip",
    "empty": "TaskPilot-empty-items.zip",
}
EXPORT_LABELS = {  # (while building, when ready)
    "all": ("Building organized ZIP...", "Organized ZIP is ready to download."),
    "organize": ("Building organized ZIP...", "Organized ZIP is ready to download."),
    "duplicates": ("Building duplicates ZIP...", "Duplicates ZIP is ready to download."),
    "empty": ("Building empty items ZIP...", "Empty items ZIP is ready to download."),
}
EXPORT_MANIFEST_NAME = "TaskPilot-export-manifest.csv"
# Abuse bounds for folders a browser reports (not a limit on files).
MAX_FOLDERS_PER_REQUEST = 5000
MAX_FOLDERS_PER_JOB = 20000


class ExportPlan:
    """Approved files (rel_path -> ZIP path, with the action) and empty folders."""

    def __init__(self, scope: str) -> None:
        self.scope = scope
        self.files: Dict[str, str] = {}
        self.actions: Dict[str, str] = {}
        self.notes: Dict[str, str] = {}
        self.folders: Dict[str, str] = {}

    def add(self, rel: str, arc: str, action: str, note: Optional[str] = None) -> None:
        self.files[rel] = arc
        self.actions[rel] = action
        if note:
            self.notes[rel] = note

    # Backward compatibility: the plan used to be a plain {rel_path: zip_path} mapping.
    def __getitem__(self, rel: str) -> str:
        return self.files[rel]

    def __contains__(self, rel: object) -> bool:
        return rel in self.files

    def __len__(self) -> int:
        return len(self.files)

    def values(self):
        return self.files.values()

    def items(self):
        return self.files.items()

    def get(self, rel: str, default: Optional[str] = None) -> Optional[str]:
        return self.files.get(rel, default)


def _manifest_csv(rows: List[List[str]]) -> str:
    """The export's manifest (action, original path, path in the ZIP, note). Cells that a
    spreadsheet would run as a formula are prefixed with an apostrophe."""
    import csv
    import io

    def cell(value: str) -> str:
        value = str(value)
        return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["action", "original_path", "zip_path", "note"])
    for row in rows:
        writer.writerow([cell(v) for v in row])
    return buf.getvalue()


def _conversion_error_message(kind: str) -> str:
    return CONVERSION_ERROR_MESSAGES.get(kind) or CONVERSION_ERROR_MESSAGES["failed"]


def safe_inspection_message(message: Optional[str]) -> Optional[str]:
    """An inspection message without the parser's own exception text (which can quote
    paths or file contents): 'PDF appears corrupted or unreadable (<detail>).' keeps only
    its first part. Anything that still looks like a path becomes a generic message."""
    if not message:
        return message
    text = re.sub(r"\s*\([^()]*(?:\([^()]*\)[^()]*)*\)\s*\.?\s*$", ".", str(message).strip())
    if _ABS_PATH.search(text) or len(text) > 300:
        return "This file could not be read."
    return text


def _release_parser_memory() -> None:
    """MuPDF keeps a cache of decoded pages/images after a document is closed; return it
    (inspection runs in the API process, which must stay small on a 512 MB instance)."""
    try:
        import pymupdf

        pymupdf.TOOLS.store_shrink(100)
    except Exception:  # noqa: BLE001 - best effort
        pass


class CloudJobError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class JobNotFound(CloudJobError):
    def __init__(self) -> None:
        super().__init__("Job not found.", status=404)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def unique_arc(path: str, taken: Set[str]) -> str:
    """A ZIP entry path not used yet (case-insensitive): 'a/b.txt' -> 'a/b (1).txt'."""
    p = PurePosixPath(path)
    parent = "" if str(p.parent) == "." else str(p.parent) + "/"
    candidate, i = path, 1
    while candidate.lower() in taken:
        candidate = f"{parent}{p.stem} ({i}){p.suffix}"
        i += 1
    taken.add(candidate.lower())
    return candidate


def relativize(obj: Any, root: str) -> Any:
    """Every string that is a path inside `root` becomes a POSIX path relative to it, so
    no server path ever reaches the client."""
    root_norm = os.path.normcase(os.path.normpath(root))
    sep = os.sep
    # Paths embedded in messages ("cannot read 'C:\...\input\a.txt'") lose the root too
    embedded = re.compile(re.escape(os.path.normpath(root)) + r"[\\/]?", re.IGNORECASE if os.name == "nt" else 0)

    def conv(s: str) -> str:
        norm = os.path.normcase(os.path.normpath(s)) if s else s
        if norm == root_norm:
            return ""
        if norm and norm.startswith(root_norm + sep):
            return os.path.normpath(s)[len(root_norm) + 1:].replace("\\", "/")
        return embedded.sub("", s) if s else s

    if isinstance(obj, dict):
        return {k: relativize(v, root) for k, v in obj.items()}
    if isinstance(obj, list):
        return [relativize(v, root) for v in obj]
    if isinstance(obj, str):
        return conv(obj)
    return obj


class CloudService:
    def __init__(self, *, settings: CloudSettings, repo: CloudJobRepository,
                 now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 run_inline: bool = False) -> None:
        self.settings = settings
        self.repo = repo
        self.storage = JobStorage(settings.storage_root)
        self.now = now_fn
        self._run_inline = run_inline  # tests: run workers synchronously
        self._reserve_lock = threading.Lock()
        self._reserved: Dict[str, int] = {}        # in-flight upload bytes per job
        self._reserved_user: Dict[str, int] = {}   # ... per user (daily quota)
        self._stop = threading.Event()
        self._sweeper: Optional[threading.Thread] = None
        # Bounds memory: heavy workers (analysis, ZIP export, conversion) queue for a slot.
        self._work_slots = threading.BoundedSemaphore(max(1, settings.max_concurrent_jobs))
        self._inspect_lock = threading.Lock()
        self._inspections: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()

    # ── helpers ──
    def _spawn(self, name: str, target: Callable[[], None]) -> None:
        if self._run_inline:
            target()
            return

        def run() -> None:
            with self._work_slots:
                target()

        threading.Thread(target=run, name=f"taskpilot-cloud-{name}", daemon=True).start()

    def _owned(self, user_id: str, job_id: str) -> Dict[str, Any]:
        try:
            uuid.UUID(str(job_id))
        except ValueError:
            raise JobNotFound() from None
        job = self.repo.get_job(job_id=str(job_id).lower(), user_id=user_id)
        if not job:
            raise JobNotFound()
        if job["purged_at"] is None and job["expires_at"] <= self.now():
            self._purge(job["job_id"], user_id, status="EXPIRED")
            job = self.repo.get_job(job_id=job["job_id"], user_id=user_id)
        return job

    def _live(self, user_id: str, job_id: str, kind: Optional[str] = None) -> Dict[str, Any]:
        job = self._owned(user_id, job_id)
        if job["status"] in TERMINAL_GONE or job["purged_at"] is not None:
            raise CloudJobError("This job's files have expired and were deleted.", status=410)
        if kind and job["kind"] != kind:
            raise CloudJobError(f"This is not a {kind} job.", status=409)
        return job

    def _require_storage_headroom(self) -> None:
        if self.repo.stored_bytes() >= self.settings.max_storage_bytes:
            raise CloudJobError("TaskPilot is busy right now. Please try again in a few minutes.", status=507)

    def _input_path(self, user_id: str, job_id: str) -> Path:
        return self.storage.area(user_id, job_id, INPUT)

    def public_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """The client view of a job (no storage keys, no server paths)."""
        files = [] if job["purged_at"] else self.repo.list_files(job_id=job["job_id"], user_id=job["user_id"])
        return {
            "job_id": job["job_id"],
            "kind": job["kind"],
            "status": job["status"],
            "phase_label": job["phase_label"],
            "progress_pct": job["progress_pct"],
            "file_count": job["file_count"],
            "total_bytes": job["total_bytes"],
            "params": job["params"],
            "result": job["result"],
            "error_message": job["error_message"],
            "expires_at": job["expires_at"].isoformat(),
            "created_at": job["created_at"].isoformat(),
            "files_available": job["purged_at"] is None,
            "inputs": [self._public_file(f) for f in files if f["role"] == INPUT],
            "outputs": [self._public_file(f) for f in files if f["role"] == OUTPUT],
        }

    @staticmethod
    def _public_file(f: Dict[str, Any]) -> Dict[str, Any]:
        return {"file_id": f["file_id"], "name": f["display_name"], "rel_path": f["rel_path"],
                "size_bytes": f["size_bytes"], "sha256": f["sha256"]}

    # ── create / list / delete ──
    def create_job(self, *, user_id: str, kind: str) -> Dict[str, Any]:
        if kind not in KINDS:
            raise CloudJobError("Unknown job type.")
        if self.repo.count_active_jobs(user_id=user_id) >= self.settings.max_active_jobs_per_user:
            raise CloudJobError("Too many active jobs. Delete an older job or wait for it to expire.", status=429)
        job_id = str(uuid.uuid4())
        now = self.now()
        self.storage.ensure_job(user_id, job_id)
        job = self.repo.create_job(job_id=job_id, user_id=user_id, kind=kind, status="UPLOADING",
                                   phase_label="Waiting for files...", params={},
                                   expires_at=now + timedelta(seconds=self.settings.job_ttl_seconds), now=now)
        return job

    def get_job(self, *, user_id: str, job_id: str) -> Dict[str, Any]:
        return self._owned(user_id, job_id)

    def list_jobs(self, *, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        out = []
        for job in self.repo.list_jobs(user_id=user_id, limit=limit):
            if job["purged_at"] is None and job["expires_at"] <= self.now():
                self._purge(job["job_id"], user_id, status="EXPIRED")
                job = self.repo.get_job(job_id=job["job_id"], user_id=user_id)
            out.append(job)
        return out

    def delete_job(self, *, user_id: str, job_id: str) -> Dict[str, Any]:
        job = self._owned(user_id, job_id)
        if job["purged_at"] is None:
            self._purge(job["job_id"], user_id, status="DELETED")
        return self.repo.get_job(job_id=job["job_id"], user_id=user_id)

    def _purge(self, job_id: str, user_id: str, *, status: str, label: Optional[str] = None) -> None:
        try:
            self.storage.purge_job(user_id, job_id)
        except OSError as exc:  # retried by the next sweep
            log.warning("cloud purge failed for a job: %s", exc.__class__.__name__)
            return
        self.repo.delete_files(job_id=job_id, user_id=user_id)
        self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), status=status,
                             purged_at=self.now(),
                             phase_label=label or ("Files deleted." if status == "DELETED" else "Expired; files deleted."))

    # ── uploads ──
    async def upload(self, *, user_id: str, job_id: str, raw_name: str, content_length: Optional[int],
                     chunks: AsyncIterator[bytes]) -> Dict[str, Any]:
        job = self._live(user_id, job_id)
        if job["status"] != "UPLOADING":
            raise CloudJobError("This job no longer accepts uploads.", status=409)
        if content_length is None:
            raise UploadRejected("Content-Length is required.", status=411)
        if content_length > self.settings.max_file_bytes:
            raise UploadRejected(f"Each file must be at most {self.settings.max_file_bytes // (1024 * 1024)} MB.", status=413)
        rel = sanitize_rel_path(raw_name)
        if job["kind"] == CONVERTER:
            rel = PurePosixPath(rel).name  # converter inputs are flat
            self._validate_converter_name(rel)
        if self.repo.rel_path_taken(job_id=job["job_id"], user_id=user_id, role=INPUT, rel_path=rel):
            raise UploadRejected("A file with this name was already uploaded to this job.", status=409)

        jid = job["job_id"]
        with self._reserve_lock:  # count, size, quotas and in-flight uploads checked together
            count, used = self.repo.input_totals(job_id=jid, user_id=user_id)
            if count >= self.settings.max_files_per_job:
                raise UploadRejected("Too many files in this job.", status=413)
            remaining = self.settings.max_batch_bytes - used - self._reserved.get(jid, 0)
            if content_length > remaining:
                raise UploadRejected(f"This upload would exceed the {self.settings.max_batch_bytes // (1024 * 1024)} MB batch limit.", status=413)
            today = self.repo.user_upload_bytes_since(user_id=user_id, since=self.now() - timedelta(hours=24))
            if today + self._reserved_user.get(user_id, 0) + content_length > self.settings.daily_upload_bytes_per_user:
                raise UploadRejected("You have reached today's upload allowance. Please try again later.", status=429)
            in_flight = sum(self._reserved.values())
            if self.repo.stored_bytes() + in_flight + content_length > self.settings.max_storage_bytes:
                raise UploadRejected("TaskPilot is busy right now. Please try again in a few minutes.", status=507)
            self._reserved[jid] = self._reserved.get(jid, 0) + content_length
            self._reserved_user[user_id] = self._reserved_user.get(user_id, 0) + content_length
        try:
            key, size, sha = await self.storage.write_stream(
                user_id, jid, rel, chunks, max_file_bytes=self.settings.max_file_bytes,
                remaining_batch_bytes=content_length)
            if size != content_length:
                self.storage.resolve_key(user_id, jid, key).unlink(missing_ok=True)
                raise UploadRejected("The upload was incomplete.", status=400)
            rec = self.repo.add_file(file_id=str(uuid.uuid4()), job_id=jid, user_id=user_id, role=INPUT,
                                     display_name=PurePosixPath(rel).name, rel_path=rel, storage_key=key,
                                     size_bytes=size, sha256=sha, now=self.now())
        finally:
            with self._reserve_lock:
                for book, key in ((self._reserved, jid), (self._reserved_user, user_id)):
                    book[key] = book.get(key, 0) - content_length
                    if book[key] <= 0:
                        book.pop(key, None)
        n, total = self.repo.input_totals(job_id=jid, user_id=user_id)
        self.repo.update_job(job_id=jid, user_id=user_id, now=self.now(), file_count=n, total_bytes=total,
                             phase_label=f"{n} file(s) uploaded.")
        return self._public_file(rec)

    @staticmethod
    def _validate_converter_name(name: str) -> None:
        from conversion.conversion_service import ALL_SUPPORTED_SOURCE_EXTS

        ext = os.path.splitext(name)[1].lower()
        if ext not in ALL_SUPPORTED_SOURCE_EXTS:
            raise UploadRejected(f"'{ext or name}' files cannot be converted.", status=415)

    # ── organizer ──
    def start_analysis(self, *, user_id: str, job_id: str) -> Dict[str, Any]:
        job = self._live(user_id, job_id, ORGANIZER)
        # A picked folder that holds only empty folders has no file to upload; its
        # declared folders are still worth checking.
        if job["file_count"] == 0 and self.storage.count_input_dirs(user_id, job["job_id"]) == 0:
            raise CloudJobError("Upload at least one file first.")
        jid = job["job_id"]
        if not self.repo.update_job(job_id=jid, user_id=user_id, now=self.now(), expect_status=("UPLOADING",),
                                    status="ANALYZING", phase_label="Analyzing files...", progress_pct=10):
            raise CloudJobError("This batch was already analyzed.", status=409)
        self._spawn(f"analyze-{jid[:8]}", lambda: self._analyze_worker(user_id, jid))
        return self.repo.get_job(job_id=jid, user_id=user_id)

    def _analyze_worker(self, user_id: str, job_id: str) -> None:
        try:
            from organizer.scanner import scan_folder

            root = self._input_path(user_id, job_id)
            scan = scan_folder(str(root), include_subfolders=True, detect_duplicates=True, generate_plan=True,
                               recent_buffer_seconds=0.0)
            data = relativize(scan.model_dump(), str(root.resolve()))
            data["folder_path"] = ""
            data["folder_name"] = "Uploaded batch"
            for section, keys in (("duplicates", ("central_duplicates_path",)),
                                  ("empty_items", ("empty_section_path", "empty_files_dir", "empty_folders_dir"))):
                if isinstance(data.get(section), dict):
                    for k in keys:
                        data[section][k] = None
            blob = json.dumps(data)
            if str(self.settings.storage_root.resolve()) in blob or str(root) in blob:
                raise RuntimeError("analysis still contains a server path")
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("ANALYZING",),
                                 status="READY", phase_label="Analysis complete.", progress_pct=100,
                                 result_json={"analysis": data})
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud analysis failed: %s", exc.__class__.__name__)
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("ANALYZING",),
                                 status="FAILED", phase_label="Analysis failed.", error_message="The files could not be analyzed.")

    # ── organizer: folders reported by the browser ──
    def declare_folders(self, *, user_id: str, job_id: str, paths: List[str]) -> Dict[str, Any]:
        """Records the folders of a picked directory (browsers that expose them: directory
        picker or drag-and-drop of a folder). Plain file uploads carry no folder that has no
        files, so without this an empty folder can never be detected. Each folder is created
        inside the job's private input area; the existing scanner then finds the empty ones."""
        job = self._live(user_id, job_id, ORGANIZER)
        if job["status"] != "UPLOADING":
            raise CloudJobError("This job no longer accepts folders.", status=409)
        if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
            raise CloudJobError("Folders must be a list of relative paths.")
        if len(paths) > MAX_FOLDERS_PER_REQUEST:
            raise CloudJobError(f"Send at most {MAX_FOLDERS_PER_REQUEST} folders per request.", status=413)
        clean: List[str] = []
        for raw in paths:
            try:
                clean.append(sanitize_rel_path(raw))
            except UploadRejected as exc:
                raise CloudJobError(f"Invalid folder path: {exc}") from None
        jid = job["job_id"]
        with self._reserve_lock:
            if self.storage.count_input_dirs(user_id, jid) + len(clean) > MAX_FOLDERS_PER_JOB:
                raise CloudJobError("This batch has too many folders.", status=413)
            created = refused = 0
            for rel in dict.fromkeys(clean):
                if self.storage.ensure_input_dir(user_id, jid, rel):
                    created += 1
                else:
                    refused += 1
        return {"declared": created, "refused": refused}

    # ── organizer: export ──
    def _export_inputs(self, job: Dict[str, Any]) -> Dict[str, Any]:
        analysis = (job["result"] or {}).get("analysis")
        if job["status"] not in ("READY", "COMPLETED") or not analysis:
            raise CloudJobError("Analyze the batch before exporting.", status=409)
        return analysis

    def preview_export(self, *, user_id: str, job_id: str, scope: str, approved_moves: List[str],
                       approved_duplicates: List[str], approved_empty_files: List[str],
                       approved_empty_folders: List[str]) -> Dict[str, Any]:
        """What an export would put in the ZIP, checked exactly like the export itself;
        nothing is built or changed."""
        job = self._live(user_id, job_id, ORGANIZER)
        analysis = self._export_inputs(job)
        plan = self._export_plan(analysis, approved_moves, approved_duplicates, approved_empty_files,
                                 approved_empty_folders, scope=scope)
        sizes = {f["rel_path"]: f["size_bytes"] for f in self.repo.list_files(job_id=job["job_id"], user_id=user_id, role=INPUT)}
        entries = [{"action": plan.actions[rel], "original_path": rel, "zip_path": arc, "size_bytes": sizes.get(rel, 0),
                    "note": plan.notes.get(rel)} for rel, arc in plan.files.items()]
        folders = [{"action": "empty_folder", "original_path": rel, "zip_path": arc + "/"} for rel, arc in plan.folders.items()]
        return {"scope": plan.scope, "zip_name": EXPORT_ZIP_NAMES[plan.scope], "entries": entries, "folders": folders,
                "file_count": len(entries), "folder_count": len(folders),
                "total_bytes": sum(e["size_bytes"] for e in entries),
                "includes_unselected_files": plan.scope == "all"}

    def start_export(self, *, user_id: str, job_id: str, approved_moves: List[str], approved_duplicates: List[str],
                     approved_empty_files: List[str], approved_empty_folders: Optional[List[str]] = None,
                     scope: str = "all") -> Dict[str, Any]:
        job = self._live(user_id, job_id, ORGANIZER)
        analysis = self._export_inputs(job)
        plan = self._export_plan(analysis, approved_moves, approved_duplicates, approved_empty_files,
                                 approved_empty_folders or [], scope=scope)
        self._require_storage_headroom()
        jid = job["job_id"]
        if not self.repo.update_job(job_id=jid, user_id=user_id, now=self.now(), expect_status=("READY", "COMPLETED"),
                                    status="EXPORTING", phase_label=EXPORT_LABELS[plan.scope][0], progress_pct=5,
                                    params_json={"scope": plan.scope, "approved_moves": len(approved_moves),
                                                 "approved_duplicates": len(approved_duplicates),
                                                 "approved_empty_files": len(approved_empty_files),
                                                 "approved_empty_folders": len(approved_empty_folders or [])}):
            raise CloudJobError("An export is already running.", status=409)
        self._spawn(f"export-{jid[:8]}", lambda: self._export_worker(user_id, jid, plan, analysis))
        return self.repo.get_job(job_id=jid, user_id=user_id)

    @staticmethod
    def _export_plan(analysis: Dict[str, Any], moves: List[str], dups: List[str], empties: List[str],
                     empty_folders: Optional[List[str]] = None, *, scope: str = "all") -> "ExportPlan":
        """rel_path -> ZIP path for each approved file (and each approved empty folder).
        Every approval is checked against the server's analysis, and a scoped export
        (one page's workflow) refuses approvals that belong to another workflow."""
        if scope not in EXPORT_SCOPES:
            raise CloudJobError("Unknown export type.")

        def norm(items: Optional[List[str]]) -> List[str]:
            items = items or []
            if not isinstance(items, list) or any(not isinstance(i, str) for i in items):
                raise CloudJobError("Approvals must be lists of file paths.")
            return [i.strip().replace("\\", "/") for i in items]

        moves, dups, empties, folders = norm(moves), norm(dups), norm(empties), norm(empty_folders)
        allowed = EXPORT_SCOPES[scope]
        for name, items in (("moves", moves), ("duplicates", dups), ("empty_files", empties), ("empty_folders", folders)):
            if items and name not in allowed:
                raise CloudJobError(f"This export only includes {EXPORT_SCOPE_LABELS[scope]}.")
        if scope != "all" and not (moves or dups or empties or folders):
            raise CloudJobError("Select at least one item to export.")

        seen: Set[str] = set()
        for item in moves + dups + empties + folders:
            if item in seen:
                raise CloudJobError("A file can be approved for only one action.")
            seen.add(item)

        movable = {e["original_path"]: e["destination_folder"] for e in (analysis.get("organization_plan") or {}).get("entries", [])
                   if e.get("proposed_action") == "MOVE"}
        dup_ok: Dict[str, str] = {}
        for g in (analysis.get("duplicates") or {}).get("groups", []):
            for f in g.get("files", []):
                if not f.get("is_suggested_retained") and f.get("path") != g.get("suggested_retained_path"):
                    dup_ok[f["path"]] = g.get("suggested_retained_path") or ""
        empty_ok = {e["path"] for e in (analysis.get("empty_items") or {}).get("empty_files", [])}
        folder_ok = {e["path"] for e in (analysis.get("empty_items") or {}).get("empty_folders", [])}

        for item in moves:
            if item not in movable:
                raise CloudJobError(f"Not an organizable file in this batch: {item}")
        for item in dups:
            if item not in dup_ok:
                raise CloudJobError(f"Not a removable duplicate copy in this batch: {item}")
        for item in empties:
            if item not in empty_ok:
                raise CloudJobError(f"Not an empty file in this batch: {item}")
        for item in folders:
            if item not in folder_ok:
                raise CloudJobError(f"Not an empty folder in this batch: {item}")

        taken: Set[str] = set()

        def place(folder: str, rel: str) -> str:
            return unique_arc(f"{sanitize_rel_path(folder)}/{PurePosixPath(rel).name}", taken)

        plan = ExportPlan(scope=scope)
        for rel in dups:
            plan.add(rel, place("Duplicates", rel), "duplicate", f"Duplicate of {dup_ok[rel]}" if dup_ok[rel] else None)
        for rel in empties:
            plan.add(rel, place("Empty Section/Empty Files", rel), "empty_file")
        for rel in moves:
            plan.add(rel, place(movable[rel], rel), "organize")
        for rel in sorted(folders):
            # The folder structure is kept, so a selected parent and child nest as they did.
            plan.folders[rel] = f"Empty Section/Empty Folders/{sanitize_rel_path(rel)}"
        return plan

    def _export_worker(self, user_id: str, job_id: str, plan: "ExportPlan", analysis: Dict[str, Any]) -> None:
        try:
            inputs = self.repo.list_files(job_id=job_id, user_id=user_id, role=INPUT)
            out_dir = self.storage.area(user_id, job_id, OUTPUT)
            scoped = plan.scope != "all"
            if scoped:
                # Each page keeps its own latest ZIP: a new export replaces only its own.
                zip_rel = f"export-{plan.scope}.zip"
                self.repo.delete_files(job_id=job_id, user_id=user_id, role=OUTPUT, rel_path=zip_rel)
                (out_dir / zip_rel).unlink(missing_ok=True)
            else:
                zip_rel = "organized.zip"
                self.repo.delete_files(job_id=job_id, user_id=user_id, role=OUTPUT)
                self.storage.clear_area(user_id, job_id, OUTPUT)
            taken_full: Set[str] = {v.lower() for v in plan.files.values()}
            zip_path = out_dir / zip_rel
            counts = {"organized": 0, "duplicates": 0, "empty_files": 0, "empty_folders": 0, "unchanged": 0}
            # A page's own export holds only what was approved there; the combined export
            # ("all", the original behaviour) also carries every other file unchanged.
            selected = [f for f in inputs if f["rel_path"] in plan.files] if scoped else inputs
            manifest: List[List[str]] = []
            with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED) as zf:
                for i, f in enumerate(selected):
                    src = self.storage.resolve_key(user_id, job_id, f["storage_key"])
                    if not src.is_file() or src.stat().st_size != f["size_bytes"] or _sha256_file(src) != f["sha256"]:
                        raise RuntimeError("an uploaded file changed or disappeared")
                    rel = f["rel_path"]
                    arc = plan.files.get(rel)
                    if arc is None:
                        arc = unique_arc(rel, taken_full)  # keep both: never overwrite inside the ZIP
                        counts["unchanged"] += 1
                    else:
                        counts[{"duplicate": "duplicates", "empty_file": "empty_files"}.get(plan.actions[rel], "organized")] += 1
                        manifest.append([plan.actions[rel], rel, arc, plan.notes.get(rel) or ""])
                    zf.write(src, arc)
                    if i % 25 == 0:
                        self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("EXPORTING",),
                                             progress_pct=5 + int(90 * (i + 1) / max(1, len(selected))))
                for rel, arc in plan.folders.items():
                    zf.writestr(zipfile.ZipInfo(arc + "/"), b"")
                    counts["empty_folders"] += 1
                    manifest.append(["empty_folder", rel + "/", arc + "/", ""])
                if scoped:
                    zf.writestr(EXPORT_MANIFEST_NAME, _manifest_csv(manifest))
            if plan.files and len(selected) != (len(plan.files) if scoped else len(inputs)):
                raise RuntimeError("an approved file is missing from the batch")
            size = zip_path.stat().st_size
            rec = self.repo.add_file(file_id=str(uuid.uuid4()), job_id=job_id, user_id=user_id, role=OUTPUT,
                                     display_name=EXPORT_ZIP_NAMES[plan.scope], rel_path=zip_rel,
                                     storage_key=self.storage.key_for(user_id, job_id, zip_path), size_bytes=size,
                                     sha256=_sha256_file(zip_path), now=self.now())
            summary = {**counts, "scope": plan.scope}
            current = (self.repo.get_job(job_id=job_id, user_id=user_id) or {}).get("result") or {}
            exports = dict(current.get("exports") or {}) if scoped else {}
            exports[plan.scope] = {**summary, "file_id": rec["file_id"]}
            result = {"analysis": analysis, "export": summary, "exports": exports}
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("EXPORTING",),
                                 status="COMPLETED", phase_label=EXPORT_LABELS[plan.scope][1], progress_pct=100,
                                 result_json=result, error_message=None)
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud export failed: job=%s scope=%s error=%s", job_id[:8], plan.scope, exc.__class__.__name__)
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("EXPORTING",),
                                 status="READY", phase_label="Export failed.", error_message="The ZIP could not be built.")

    # ── converter ──
    def _inspection_key(self, user_id: str, job_id: str, inputs: List[Dict[str, Any]]) -> tuple:
        return (user_id, job_id, tuple(sorted((f["file_id"], f["sha256"], int(f["size_bytes"])) for f in inputs)))

    def inspect(self, *, user_id: str, job_id: str) -> Dict[str, Any]:
        """What each uploaded file is, whether it can be converted, and the formats all the
        valid files share. Cached for the job's exact set of uploads (a new upload changes
        the key), so a second request does not parse every file again."""
        job = self._live(user_id, job_id, CONVERTER)
        inputs = self.repo.list_files(job_id=job["job_id"], user_id=user_id, role=INPUT)
        if not inputs:
            raise CloudJobError("Upload at least one file first.")
        key = self._inspection_key(user_id, job["job_id"], inputs)
        with self._inspect_lock:
            cached = self._inspections.get(key)
            if cached is not None:
                self._inspections.move_to_end(key)
                return deepcopy(cached)
        data = self._inspect_uncached(user_id, job["job_id"], inputs)
        with self._inspect_lock:
            self._inspections[key] = deepcopy(data)
            while len(self._inspections) > _INSPECTION_CACHE_SIZE:
                self._inspections.popitem(last=False)
        return data

    def _inspect_uncached(self, user_id: str, job_id: str, inputs: List[Dict[str, Any]]) -> Dict[str, Any]:
        from conversion.conversion_service import inspect_files_for_conversion

        paths = [str(self.storage.resolve_key(user_id, job_id, f["storage_key"])) for f in inputs]
        root = str(self.storage.job_dir(user_id, job_id).resolve())
        try:
            # The job folder stands in for the desktop: the server's own Desktop is never consulted.
            result = inspect_files_for_conversion(paths, desktop_override=root).model_dump()
        finally:
            _release_parser_memory()
        data = relativize(result, root)
        data["default_destination"] = ""
        by_rel = {f["storage_key"]: f["file_id"] for f in inputs}
        for f in data.get("files", []):
            f["file_id"] = by_rel.get(f.get("original_path"))
            f["error_message"] = safe_inspection_message(f.get("error_message"))
        return data

    def _forget_inspections(self, job_id: str) -> None:
        with self._inspect_lock:
            for key in [k for k in self._inspections if k[1] == job_id]:
                self._inspections.pop(key, None)

    def start_conversion(self, *, user_id: str, job_id: str, target_format: str, conversion_mode: Optional[str]) -> Dict[str, Any]:
        from conversion.conversion_service import TARGET_METADATA

        job = self._live(user_id, job_id, CONVERTER)
        target = (target_format or "").strip().upper()
        if target not in TARGET_METADATA:
            raise CloudJobError("Unsupported conversion target.")
        mode = (conversion_mode or "").strip().lower() or None
        if mode and mode not in ("editable", "preserve_appearance"):
            raise CloudJobError("Unsupported conversion mode.")
        if job["status"] != "UPLOADING":
            raise CloudJobError("This job was already converted.", status=409)
        inspection = self.inspect(user_id=user_id, job_id=job_id)  # cached from the format choice
        valid = [f for f in inspection["files"] if f.get("valid")]
        if not valid:
            raise CloudJobError("None of the uploaded files can be converted.")
        if target not in {t["target_format"] for t in inspection["compatible_targets"]}:
            raise CloudJobError("This format is not available for all uploaded files.")
        self._require_storage_headroom()
        jid = job["job_id"]
        skipped = [{"name": f["name"], "status": "SKIPPED", "error_code": "invalid",
                    "error_message": f.get("error_message") or "This file cannot be converted."}
                   for f in inspection["files"] if not f.get("valid")]
        if not self.repo.update_job(job_id=jid, user_id=user_id, now=self.now(), expect_status=("UPLOADING",),
                                    status="PROCESSING", phase_label=f"Converting {len(valid)} file(s) to {target}...",
                                    progress_pct=5, params_json={"target_format": target, "conversion_mode": mode}):
            raise CloudJobError("This job was already converted.", status=409)
        self._forget_inspections(jid)
        self._spawn(f"convert-{jid[:8]}", lambda: self._convert_worker(user_id, jid, target, mode, valid, skipped))
        return self.repo.get_job(job_id=jid, user_id=user_id)

    def _convert_worker(self, user_id: str, job_id: str, target: str, mode: Optional[str], valid: List[Dict[str, Any]],
                        skipped: Optional[List[Dict[str, Any]]] = None) -> None:
        # Phase 4: every conversion runs in an isolated child process (cloud/sandbox.py).
        from .sandbox import SandboxError, run_conversion

        out_root = self.storage.area(user_id, job_id, OUTPUT)
        out_dir = str(out_root)
        work_dir = self.storage.job_dir(user_id, job_id) / "work"
        reserved: Set[str] = set()
        recorded: Set[str] = set()
        items: List[Dict[str, Any]] = []
        done = failed = 0

        def record(path: str) -> Dict[str, Any]:
            p = Path(path)
            key = self.storage.key_for(user_id, job_id, p)  # raises if outside the job folder
            if not key.startswith(f"{OUTPUT}/"):
                raise RuntimeError("converter output outside the output folder")
            if not p.is_file():
                raise RuntimeError("converter output is missing")
            rec = self.repo.add_file(file_id=str(uuid.uuid4()), job_id=job_id, user_id=user_id, role=OUTPUT,
                                     display_name=p.name, rel_path=p.name, storage_key=key,
                                     size_bytes=p.stat().st_size, sha256=_sha256_file(p), now=self.now())
            recorded.add(p.name.lower())
            return rec

        def discard_unrecorded() -> None:
            """Files a failed conversion left behind (e.g. pages written before a timeout
            killed the child) are neither listed nor downloadable: remove them."""
            try:
                for p in out_root.iterdir():
                    if p.is_file() and p.name.lower() not in recorded:
                        p.unlink(missing_ok=True)
            except OSError:
                pass

        def describe(exc: BaseException) -> tuple:
            if isinstance(exc, SandboxError):
                return exc.kind, exc.error_class or "SandboxError", exc.returncode
            return "failed", exc.__class__.__name__, None

        def log_failure(index: int, source_format: str, exc: BaseException, started: float) -> str:
            kind, error_class, code = describe(exc)
            # Diagnostics for developers; no file names, paths or exception text.
            log.warning("cloud conversion item failed: job=%s item=%d source=%s target=%s kind=%s error=%s exit=%s "
                        "elapsed=%.1fs", job_id[:8], index, source_format, target, kind, error_class, code,
                        time.monotonic() - started)
            return kind

        try:
            srcs = [str(self.storage.resolve_key(user_id, job_id, f["original_path"])) for f in valid]
            if target == "MERGE_PDF":
                started = time.monotonic()
                try:
                    merged = run_conversion({"op": "merge", "sources": srcs, "out_dir": out_dir, "reserved": []},
                                            work_dir=work_dir)["output"]
                    rec = record(merged)
                    done = len(valid)
                    items = [{"name": f["name"], "status": "COMPLETED", "output_file_id": rec["file_id"],
                              "output_file_ids": [rec["file_id"]]} for f in valid]
                except Exception as exc:  # noqa: BLE001
                    kind = log_failure(0, "MERGE", exc, started)
                    discard_unrecorded()
                    failed = len(valid)
                    items = [{"name": f["name"], "status": "FAILED", "error_code": kind,
                              "error_message": _conversion_error_message(kind)} for f in valid]
            else:
                for i, (f, src) in enumerate(zip(valid, srcs)):
                    started = time.monotonic()
                    try:
                        res = run_conversion({"op": "item", "source": src, "source_format": f["source_format"], "target": target,
                                              "mode": mode, "out_dir": out_dir, "reserved": sorted(reserved)},
                                             work_dir=work_dir)
                        outputs = res.get("outputs") or [res["output"]]
                        recs = [record(path) for path in outputs]
                        for path in outputs:
                            reserved.add(str(path).lower())
                        item = {"name": f["name"], "status": "COMPLETED", "output_file_id": recs[0]["file_id"],
                                "output_file_ids": [r["file_id"] for r in recs], "warnings": res.get("warnings", [])}
                        if isinstance(res.get("quality"), dict):
                            item["quality"] = res["quality"]  # PDF -> DOCX quality report
                        items.append(item)
                        done += 1
                    except Exception as exc:  # noqa: BLE001 - one file failing does not stop the batch
                        kind = log_failure(i, f.get("source_format") or "?", exc, started)
                        discard_unrecorded()
                        items.append({"name": f["name"], "status": "FAILED", "error_code": kind,
                                      "error_message": _conversion_error_message(kind)})
                        failed += 1
                    self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("PROCESSING",),
                                         progress_pct=5 + int(90 * (i + 1) / len(valid)),
                                         phase_label=f"Converted {done} of {len(valid)}...")
            status = "COMPLETED" if failed == 0 else ("PARTIAL" if done else "FAILED")
            kinds = {it.get("error_code") for it in items if it["status"] == "FAILED"}
            job_error = None
            if not done:
                job_error = _conversion_error_message(kinds.pop()) if len(kinds) == 1 else "No file could be converted."
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("PROCESSING",),
                                 status=status, progress_pct=100,
                                 phase_label=f"{done} converted, {failed} failed." if failed else f"{done} file(s) converted.",
                                 result_json={"target_format": target, "items": items + list(skipped or []),
                                              "completed_count": done, "failed_count": failed,
                                              "skipped_count": len(skipped or [])},
                                 error_message=job_error)
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud conversion failed: job=%s target=%s error=%s", job_id[:8], target, exc.__class__.__name__)
            discard_unrecorded()
            self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("PROCESSING",),
                                 status="FAILED", phase_label="Conversion failed.", error_message="The conversion could not be completed.",
                                 result_json={"target_format": target, "items": items + list(skipped or []),
                                              "completed_count": done, "failed_count": failed,
                                              "skipped_count": len(skipped or [])})

    def outputs_zip(self, *, user_id: str, job_id: str) -> tuple:
        """Every output of a converter job in one ZIP (stored, not recompressed: most
        outputs are already compressed and the server CPU is small). Written to the job's
        work folder; the caller deletes it after sending. Returns (path, download_name)."""
        job = self._live(user_id, job_id, CONVERTER)
        outputs = self.repo.list_files(job_id=job["job_id"], user_id=user_id, role=OUTPUT)
        if not outputs:
            raise CloudJobError("This job has no converted files.", status=404)
        work = self.storage.job_dir(user_id, job["job_id"]) / "work"
        work.mkdir(parents=True, exist_ok=True)
        zip_path = work / f"outputs-{uuid.uuid4().hex}.zip"
        taken: Set[str] = set()
        try:
            with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_STORED) as zf:
                for f in outputs:
                    src = self.storage.resolve_key(user_id, job["job_id"], f["storage_key"])
                    if not src.is_file():
                        raise CloudJobError("A converted file is missing. Please convert again.", status=410)
                    zf.write(src, unique_arc(PurePosixPath(f["display_name"]).name, taken))
        except BaseException:
            zip_path.unlink(missing_ok=True)
            raise
        return zip_path, "TaskPilot-converted.zip"

    # ── downloads / previews ──
    def file_for_download(self, *, user_id: str, job_id: str, file_id: str) -> tuple:
        job = self._live(user_id, job_id)
        try:
            uuid.UUID(str(file_id))
        except ValueError:
            raise CloudJobError("File not found.", status=404) from None
        rec = self.repo.get_file(file_id=str(file_id).lower(), job_id=job["job_id"], user_id=user_id)
        if not rec:
            raise CloudJobError("File not found.", status=404)
        path = self.storage.resolve_key(user_id, job["job_id"], rec["storage_key"])
        if not path.is_file():
            raise CloudJobError("File not found.", status=404)
        return rec, path

    def preview(self, *, user_id: str, job_id: str, file_id: str) -> Dict[str, Any]:
        from conversion.conversion_service import generate_safe_output_preview

        rec, path = self.file_for_download(user_id=user_id, job_id=job_id, file_id=file_id)
        data = generate_safe_output_preview(str(path)).model_dump()
        data["file_path"] = ""
        data["file_id"] = rec["file_id"]
        data["filename"] = rec["display_name"]
        return relativize(data, str(self.storage.job_dir(user_id, rec["job_id"]).resolve()))

    # ── restart recovery ──
    def recover_after_restart(self) -> int:
        """Run once when the service starts, before it accepts traffic.

        Job files live on this instance's local disk. On a host with an ephemeral filesystem
        (Render: every restart, spin-down and deploy) they are gone after a restart, so a job
        whose folder is missing is closed as expired instead of pointing at files that no
        longer exist (and holding storage quota). A job that was being processed when the
        previous process stopped can never finish: it is marked failed (an export returns to
        READY, its analysis is still valid). Returns the number of jobs changed.
        """
        changed = 0
        for job_id, user_id in self.repo.live_job_keys():
            try:
                folder_exists = self.storage.job_dir(user_id, job_id).is_dir()
            except ValueError:
                continue
            if not folder_exists:
                self._purge(job_id, user_id, status="EXPIRED",
                            label="The server restarted and this job's files were deleted. Please upload them again.")
                changed += 1
                continue
            job = self.repo.get_job(job_id=job_id, user_id=user_id)
            status = (job or {}).get("status")
            if status == "EXPORTING":
                ok = self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=("EXPORTING",),
                                          status="READY", phase_label="Export interrupted.",
                                          error_message="The server restarted while building the ZIP. Please try again.")
            elif status in ("ANALYZING", "PROCESSING"):
                ok = self.repo.update_job(job_id=job_id, user_id=user_id, now=self.now(), expect_status=(status,),
                                          status="FAILED", phase_label="Interrupted.",
                                          error_message="The server restarted while this job was running. Please start it again.")
            else:
                ok = False
            changed += 1 if ok else 0
        return changed

    # ── expiry ──
    def sweep(self) -> int:
        """Deletes files of expired jobs and any job folder without a live record."""
        purged = 0
        for job_id, user_id in self.repo.expired_jobs(now=self.now()):
            self._purge(job_id, user_id, status="EXPIRED")
            purged += 1
        live = {(u, j) for j, u in self.repo.live_job_keys()}
        for user_id, job_id in self.storage.orphan_job_dirs(live):
            try:
                self.storage.purge_job(user_id, job_id)
                purged += 1
            except OSError:
                pass
        return purged

    def start_sweeper(self) -> None:
        if self._sweeper is not None:
            return

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.sweep()
                except Exception as exc:  # noqa: BLE001
                    log.warning("cloud sweep failed: %s", exc.__class__.__name__)
                self._stop.wait(self.settings.sweep_interval_seconds)

        self._sweeper = threading.Thread(target=loop, name="taskpilot-cloud-sweeper", daemon=True)
        self._sweeper.start()

    def stop(self) -> None:
        self._stop.set()


# ── process-wide instance (cloud mode) ───────────────────────────────────────
_SERVICE: Optional[CloudService] = None
_SERVICE_LOCK = threading.Lock()


def get_cloud_service() -> CloudService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            from auth.dependencies import get_auth_service
            from .config import load_cloud_settings

            auth = get_auth_service().settings
            cfg = load_cloud_settings(max_file_bytes=auth.web_max_file_bytes, max_batch_bytes=auth.web_max_batch_bytes,
                                      database_url=auth.database_url,
                                      auth_sqlite_path=None if auth.database_url else auth.resolve_sqlite_auth_path())
            import db_migrations  # Phase 4: external mode checks the schema, never changes it

            external = db_migrations.prepare_schema(cfg.database_url, db_migrations.REQUIRED_VERSIONS)
            repo = CloudJobRepository(sqlite_path=cfg.sqlite_path, database_url=cfg.database_url)
            if not external:
                repo.apply_migrations()
            svc = CloudService(settings=cfg, repo=repo)
            svc.recover_after_restart()
            svc.sweep()
            svc.start_sweeper()
            _SERVICE = svc
        return _SERVICE


def set_cloud_service_for_testing(svc: Optional[CloudService]) -> None:
    global _SERVICE
    with _SERVICE_LOCK:
        _SERVICE = svc
