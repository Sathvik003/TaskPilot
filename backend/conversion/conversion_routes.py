"""
FastAPI Router for TaskPilot File Converter (/conversion/*)
----------------------------------------------------------
Isolated from /organizer/* endpoints and protected by TaskPilot's ephemeral
local API authorization token for mutating or native-action endpoints.
"""

import mimetypes
import os
import ctypes
from pathlib import Path
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse

from local_data.authz import current_scope, not_found
from organizer.auth import verify_auth_token
from organizer.dialog import pick_folder_native
from .conversion_schemas import (
    ConversionCapabilitiesResponse,
    ConversionHistoryEntry,
    ConversionJobStatusResponse,
    ConversionPreviewResponse,
    InspectConversionRequest,
    InspectConversionResponse,
    OpenOutputFolderRequest,
    SaveAsRequest,
    SaveAsResponse,
    SelectDestinationResponse,
    SelectFilesResponse,
    StartConversionJobRequest,
)
from .conversion_service import (
    cancel_conversion_job,
    generate_safe_output_preview,
    get_conversion_capabilities,
    get_conversion_job_status,
    inspect_files_for_conversion,
    is_owned_output,
    list_conversion_history,
    open_output_folder_safe,
    render_pdf_page_png_bytes,
    save_converted_file_as,
    start_conversion_job,
    validate_existing_output_file,
)

router = APIRouter(prefix="/conversion", tags=["File Converter"])


def _require_owned_output(path: str, *, folder_ok: bool = False) -> None:
    """Phase 2B: path-based endpoints serve only outputs of the caller's own conversions
    (when the desktop backend enforces isolation). Not-owned and missing look the same."""
    if not is_owned_output(path, current_scope(), folder_ok=folder_ok):
        raise not_found("Output file")


def _pick_multiple_files_native() -> tuple[bool, List[str], str]:
    root = None
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)

        initial_dir = str(Path.home())
        downloads_dir = Path.home() / "Downloads"
        if downloads_dir.exists():
            initial_dir = str(downloads_dir)

        paths = filedialog.askopenfilenames(
            parent=root,
            title="Select Files to Convert - TaskPilot",
            initialdir=initial_dir,
            filetypes=[
                (
                    "Supported Files",
                    "*.png *.jpg *.jpeg *.webp *.gif *.bmp *.svg *.pdf *.docx *.xlsx *.xlsm *.csv *.txt *.md *.log *.html *.htm *.json *.xml *.pptx *.ppt",
                ),
                ("All Files", "*.*"),
            ],
        )
        if paths:
            normalized = [os.path.normpath(p) for p in paths if p]
            return True, normalized, f"Selected {len(normalized)} file(s)."
        return False, [], "File selection was cancelled."
    except Exception as exc:
        return False, [], f"Native file picker could not be opened: {exc}"
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


@router.get("/capabilities", response_model=ConversionCapabilitiesResponse)
def read_conversion_capabilities():
    try:
        return get_conversion_capabilities()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read conversion capabilities: {exc}",
        )


@router.post("/select-files", response_model=SelectFilesResponse)
def select_conversion_files():
    selected, paths, msg = _pick_multiple_files_native()
    if not selected or not paths:
        return SelectFilesResponse(selected=False, files=[], message=msg)

    inspected = inspect_files_for_conversion(paths)
    return SelectFilesResponse(
        selected=True,
        files=[f.model_dump() for f in inspected.files],
        message=msg,
    )


@router.post("/select-destination", response_model=SelectDestinationResponse)
def select_conversion_destination():
    selected, folder_path, msg = pick_folder_native()
    return SelectDestinationResponse(
        selected=selected,
        destination_path=folder_path,
        message=msg,
    )


def _read_windows_clipboard_file_paths() -> List[str]:
    """Read-only inspection of CF_HDROP file paths from Windows Explorer clipboard."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    CF_HDROP = 15
    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    if not user32.OpenClipboard(None):
        return []
    paths: List[str] = []
    try:
        h_drop = user32.GetClipboardData(CF_HDROP)
        if not h_drop:
            return []
        count = shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0)
        for i in range(min(count, 200)):
            length = shell32.DragQueryFileW(h_drop, i, None, 0)
            if length <= 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 2)
            shell32.DragQueryFileW(h_drop, i, buf, length + 1)
            if buf.value:
                paths.append(os.path.normpath(buf.value))
    finally:
        user32.CloseClipboard()
    return paths


@router.post("/clipboard-files", response_model=SelectFilesResponse)
def read_clipboard_conversion_files():
    """Returns inspected file paths from OS clipboard when copied via File Explorer (Ctrl+C)."""
    try:
        paths = _read_windows_clipboard_file_paths()
        if not paths:
            return SelectFilesResponse(
                selected=False,
                files=[],
                message="Clipboard does not contain copied files from Explorer.",
            )
        inspected = inspect_files_for_conversion(paths)
        return SelectFilesResponse(
            selected=True,
            files=[f.model_dump() for f in inspected.files],
            message=f"Pasted {len(inspected.files)} file(s) from clipboard.",
        )
    except Exception as exc:
        return SelectFilesResponse(
            selected=False,
            files=[],
            message=f"Could not read clipboard files: {exc}",
        )


@router.post("/inspect", response_model=InspectConversionResponse)
def inspect_conversion_selection(request: InspectConversionRequest):
    try:
        return inspect_files_for_conversion(request.file_paths)
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to inspect files for conversion: {exc}",
        )


@router.post("/jobs", response_model=ConversionJobStatusResponse)
def create_conversion_job(
    request: StartConversionJobRequest,
    _token: str = Depends(verify_auth_token),
):
    try:
        return start_conversion_job(
            file_paths=request.file_paths,
            target_format=request.target_format,
            destination_dir=request.destination_dir,
            conversion_mode=request.conversion_mode,
        )
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start conversion job: {exc}",
        )


@router.get("/jobs/{job_id}", response_model=ConversionJobStatusResponse)
def read_conversion_job(job_id: str):
    try:
        return get_conversion_job_status(job_id, owner=current_scope())
    except KeyError as key_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(key_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve conversion job status: {exc}",
        )


@router.post("/jobs/{job_id}/cancel", response_model=ConversionJobStatusResponse)
def request_cancel_conversion_job(
    job_id: str,
    _token: str = Depends(verify_auth_token),
):
    try:
        return cancel_conversion_job(job_id, owner=current_scope())
    except KeyError as key_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(key_err))


@router.get("/history", response_model=List[ConversionHistoryEntry])
def read_conversion_history(limit: int = 50):
    try:
        return list_conversion_history(limit=limit, owner=current_scope())
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load conversion history: {exc}",
        )


@router.post("/open-folder")
def open_conversion_output_folder(
    request: OpenOutputFolderRequest,
    _token: str = Depends(verify_auth_token),
):
    _require_owned_output(request.folder_or_file_path, folder_ok=True)
    try:
        msg = open_output_folder_safe(request.folder_or_file_path)
        return {"ok": True, "message": msg}
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        )


@router.get("/preview", response_model=ConversionPreviewResponse)
def read_conversion_preview(path: str = Query(..., min_length=1)):
    _require_owned_output(path)
    try:
        return generate_safe_output_preview(path)
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate file preview: {exc}",
        )


@router.get("/pdf-page")
def read_conversion_pdf_page(
    path: str = Query(..., min_length=1),
    page: int = Query(0, ge=0),
):
    _require_owned_output(path)
    try:
        png_bytes = render_pdf_page_png_bytes(path, page_index=page)
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )
    except FileNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to render PDF page preview: {exc}",
        )


@router.get("/file")
def read_conversion_output_file(
    path: str = Query(..., min_length=1),
    download: bool = Query(False),
):
    _require_owned_output(path)
    try:
        resolved = validate_existing_output_file(path)
    except FileNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))

    ext = os.path.splitext(resolved)[1].lower()
    fname = os.path.basename(resolved)
    guessed, _ = mimetypes.guess_type(resolved)
    if ext in (".html", ".htm") and not download:
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = guessed or "application/octet-stream"

    safe_headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
        "Cache-Control": "no-store",
    }
    if download:
        return FileResponse(
            path=resolved,
            media_type=media_type,
            filename=fname,
            headers=safe_headers,
        )
    return FileResponse(
        path=resolved,
        media_type=media_type,
        headers=safe_headers,
    )


@router.post("/save-as", response_model=SaveAsResponse)
def save_conversion_output_as(
    request: SaveAsRequest,
    _token: str = Depends(verify_auth_token),
):
    _require_owned_output(request.source_output_path)
    try:
        return save_converted_file_as(
            source_output_path=request.source_output_path,
            destination_path=request.destination_path,
            confirm_overwrite=request.confirm_overwrite,
        )
    except FileNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except ValueError as val_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save file: {exc}",
        )
