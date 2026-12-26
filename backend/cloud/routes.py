"""
Phase 3 — cloud processing API (/api/cloud/*), mounted only in cloud runtime mode.

Authentication: the web session (HttpOnly cookie) or a desktop bearer token, through the
existing auth dependencies. Every state-changing request also needs the session-bound
CSRF token. The user is always the authenticated principal; no request field can name
another user, and another user's job or file answers exactly like a missing one (404).
"""

from __future__ import annotations

import mimetypes
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from auth.dependencies import get_auth_service, get_current_principal, require_cloud_upload_auth, require_csrf

from .service import KINDS, CloudJobError, CloudService, get_cloud_service
from .storage import UploadRejected

router = APIRouter(prefix="/api/cloud", tags=["Cloud processing"])

_SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox",
    "Cache-Control": "no-store",
}
# Types the browser may display inline (never HTML/SVG/scripts)
_INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "application/pdf", "text/plain"}


def _uid(principal) -> str:
    return str(principal.user["id"])


def _fail(exc: Exception) -> HTTPException:
    status = getattr(exc, "status", 400)
    return HTTPException(status_code=status, detail=str(exc))


class CreateJobRequest(BaseModel):
    kind: str = Field(..., pattern="^(organizer|converter)$")


class ExportRequest(BaseModel):
    approved_moves: List[str] = Field(default_factory=list, max_length=5000)
    approved_duplicates: List[str] = Field(default_factory=list, max_length=5000)
    approved_empty_files: List[str] = Field(default_factory=list, max_length=5000)
    approved_empty_folders: List[str] = Field(default_factory=list, max_length=5000)
    # "all" (default, the original combined export) or one page's own export:
    # "organize", "duplicates", "empty"
    scope: str = Field(default="all", pattern="^(all|organize|duplicates|empty)$")


class FoldersRequest(BaseModel):
    paths: List[str] = Field(default_factory=list, max_length=5000)


class ConvertRequest(BaseModel):
    target_format: str = Field(..., min_length=1, max_length=32)
    conversion_mode: Optional[str] = Field(default=None, max_length=32)


@router.get("/limits")
def cloud_limits(principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    from conversion.conversion_service import ALL_SUPPORTED_SOURCE_EXTS

    s = svc.settings
    return {"max_file_bytes": s.max_file_bytes, "max_batch_bytes": s.max_batch_bytes,
            "max_files_per_job": s.max_files_per_job, "job_ttl_seconds": s.job_ttl_seconds,
            "max_active_jobs": s.max_active_jobs_per_user,
            # The file picker offers exactly what the converter accepts (uploads are checked again).
            "converter_extensions": list(ALL_SUPPORTED_SOURCE_EXTS)}


@router.get("/jobs")
def list_jobs(kind: Optional[str] = Query(default=None), limit: int = Query(default=50, ge=1, le=200),
              principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    jobs = svc.list_jobs(user_id=_uid(principal), limit=limit)
    if kind in KINDS:
        jobs = [j for j in jobs if j["kind"] == kind]
    return [svc.public_job(j) for j in jobs]


@router.post("/jobs")
def create_job(body: CreateJobRequest, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.create_job(user_id=_uid(principal), kind=body.kind))
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.get("/jobs/{job_id}")
def get_job(job_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.get_job(user_id=_uid(principal), job_id=job_id))
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.delete("/jobs/{job_id}")
def delete_job(job_id: str, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.delete_job(user_id=_uid(principal), job_id=job_id))
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/upload-token")
def create_upload_token(job_id: str, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service),
                        auth=Depends(get_auth_service)):
    """Job-scoped, short-lived token so the web app can PUT files straight to the API host
    (the same-origin web proxy has request-size limits). Web sessions only; the job must
    belong to the signed-in user (another user's job answers 404)."""
    if principal.auth_scheme != "web_cookie":
        raise HTTPException(status_code=400, detail="Upload tokens are only issued to web sessions.")
    try:
        svc.get_job(user_id=_uid(principal), job_id=job_id)
    except CloudJobError as exc:
        raise _fail(exc) from None
    return JSONResponse(
        auth.issue_cloud_upload_token(user_id=_uid(principal), session_id=principal.session_id, job_id=job_id),
        headers={"Cache-Control": "no-store"},
    )


@router.put("/jobs/{job_id}/files")
async def upload_file(job_id: str, request: Request, name: str = Query(..., min_length=1, max_length=512),
                      principal=Depends(require_cloud_upload_auth), svc: CloudService = Depends(get_cloud_service)):
    """Streams ONE explicitly selected browser file (raw request body) into the job.
    Authenticated by session (+CSRF) or by that job's upload token."""
    raw_len = request.headers.get("content-length")
    try:
        length = int(raw_len) if raw_len is not None else None
        if length is not None and length < 0:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid Content-Length.") from None
    try:
        return await svc.upload(user_id=_uid(principal), job_id=job_id, raw_name=name, content_length=length,
                                chunks=request.stream())
    except (CloudJobError, UploadRejected) as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/analyze")
def analyze(job_id: str, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.start_analysis(user_id=_uid(principal), job_id=job_id))
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/export")
def export(job_id: str, body: ExportRequest, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.start_export(user_id=_uid(principal), job_id=job_id, approved_moves=body.approved_moves,
                                               approved_duplicates=body.approved_duplicates,
                                               approved_empty_files=body.approved_empty_files,
                                               approved_empty_folders=body.approved_empty_folders, scope=body.scope))
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/export-preview")
def export_preview(job_id: str, body: ExportRequest, principal=Depends(require_csrf),
                   svc: CloudService = Depends(get_cloud_service)):
    """What the export would contain (validated like the export; nothing is built)."""
    try:
        return svc.preview_export(user_id=_uid(principal), job_id=job_id, scope=body.scope,
                                  approved_moves=body.approved_moves, approved_duplicates=body.approved_duplicates,
                                  approved_empty_files=body.approved_empty_files,
                                  approved_empty_folders=body.approved_empty_folders)
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/folders")
def declare_folders(job_id: str, body: FoldersRequest, principal=Depends(require_csrf),
                    svc: CloudService = Depends(get_cloud_service)):
    """Folders of a picked directory, so empty folders can be detected (organizer jobs)."""
    try:
        return svc.declare_folders(user_id=_uid(principal), job_id=job_id, paths=body.paths)
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.get("/jobs/{job_id}/inspect")
def inspect(job_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.inspect(user_id=_uid(principal), job_id=job_id)
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.post("/jobs/{job_id}/convert")
def convert(job_id: str, body: ConvertRequest, principal=Depends(require_csrf), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.public_job(svc.start_conversion(user_id=_uid(principal), job_id=job_id, target_format=body.target_format,
                                                   conversion_mode=body.conversion_mode))
    except CloudJobError as exc:
        raise _fail(exc) from None


def _file(svc: CloudService, principal, job_id: str, file_id: str):
    try:
        return svc.file_for_download(user_id=_uid(principal), job_id=job_id, file_id=file_id)
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.get("/jobs/{job_id}/files/{file_id}/download")
def download(job_id: str, file_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    rec, path = _file(svc, principal, job_id, file_id)
    return FileResponse(path=path, media_type="application/octet-stream", filename=rec["display_name"], headers=_SAFE_HEADERS)


@router.get("/jobs/{job_id}/outputs.zip")
def download_all_outputs(job_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    """Every converted file of a job in one ZIP (e.g. all pages of a PDF converted to images)."""
    try:
        path, name = svc.outputs_zip(user_id=_uid(principal), job_id=job_id)
    except CloudJobError as exc:
        raise _fail(exc) from None
    return FileResponse(path=path, media_type="application/zip", filename=name, headers=_SAFE_HEADERS,
                        background=BackgroundTask(_remove_quietly, str(path)))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@router.get("/jobs/{job_id}/files/{file_id}/content")
def content(job_id: str, file_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    """Inline display for previews; anything not on the safe list is served as plain bytes."""
    rec, path = _file(svc, principal, job_id, file_id)
    guessed, _ = mimetypes.guess_type(rec["display_name"])
    media = guessed if guessed in _INLINE_TYPES else "application/octet-stream"
    return FileResponse(path=path, media_type=media, headers=_SAFE_HEADERS)


@router.get("/jobs/{job_id}/files/{file_id}/preview")
def preview(job_id: str, file_id: str, principal=Depends(get_current_principal), svc: CloudService = Depends(get_cloud_service)):
    try:
        return svc.preview(user_id=_uid(principal), job_id=job_id, file_id=file_id)
    except CloudJobError as exc:
        raise _fail(exc) from None


@router.get("/jobs/{job_id}/files/{file_id}/pdf-page")
def pdf_page(job_id: str, file_id: str, page: int = Query(0, ge=0, le=5000), principal=Depends(get_current_principal),
             svc: CloudService = Depends(get_cloud_service)):
    from conversion.conversion_service import render_pdf_page_png_bytes

    _, path = _file(svc, principal, job_id, file_id)
    try:
        png = render_pdf_page_png_bytes(str(path), page_index=page)
    except (ValueError, FileNotFoundError):
        raise HTTPException(status_code=400, detail="This page cannot be previewed.") from None
    return Response(content=png, media_type="image/png", headers=_SAFE_HEADERS)
