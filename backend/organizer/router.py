"""
TaskPilot File Organizer - API Router
-------------------------------------
Provides endpoints for:
- Spawning the native Windows folder picker dialog (POST /organizer/select-folder)
- Listing safe quick-access folders (GET /organizer/quick-folders)
- Performing safe, read-only folder scans (POST /organizer/scan)
- Dedicated duplicate detection (POST /organizer/duplicates)
- Dedicated organization preview plan (POST /organizer/preview-plan)
- Phase 3: Approval-based execution engine (POST /organizer/execute)
- Phase 3: Safe rollback engine (POST /organizer/rollback)
- Phase 3: Transaction history (GET /organizer/sessions, GET /organizer/sessions/{session_id})
"""

from typing import List
from fastapi import APIRouter, HTTPException, status, Depends

from .auth import get_auth_token, verify_auth_token

from .schemas import (
    SelectFolderResponse,
    QuickFoldersResponse,
    ScanRequest,
    ScanResponse,
    DuplicateSummary,
    OrganizationSummary,
    ExecuteRequest,
    ExecuteResponse,
    NormalOrganizationExecuteRequest,
    ExecutionJobStartResponse,
    ExecutionJobStatusResponse,
    QuarantineRecoveryPreviewRequest,
    QuarantineRecoveryPreviewResponse,
    RollbackRequest,
    RollbackResponse,
    SessionHistoryResponse,
    DuplicateReviewPreviewRequest,
    DuplicateReviewPreviewResponse,
    DuplicateReviewExecuteRequest,
    EmptyReviewPreviewRequest,
    EmptyReviewPreviewResponse,
    EmptyReviewExecuteRequest,
    ScanJobStartResponse,
    ScanJobStatusResponse,
)
from .dialog import pick_folder_native, get_quick_access_folders
from .scanner import scan_folder, validate_folder_path
from .scan_jobs import start_scan_job, get_scan_job_status
from .execution import (
    execute_organization_plan,
    preview_duplicate_review_plan,
    execute_duplicate_review_plan,
    preview_empty_review_plan,
    execute_empty_review_plan,
    preview_quarantine_recovery_plan,
)
from .execution_jobs import (
    start_normal_organization_job,
    start_duplicate_review_job,
    start_rollback_job,
    resume_execution_job,
    get_execution_job_status,
    list_execution_jobs,
    get_active_job_session_ids,
)
from .rollback import rollback_session
from .history import (
    get_execution_job_record,
    get_sessions,
    get_session,
    get_session_owner,
    get_session_records,
    reconcile_stale_sessions,
)
from local_data.authz import current_scope, not_found

router = APIRouter()


# ── Phase 2B: ownership guards ───────────────────────────────────────────────
# When the desktop backend enforces isolation, a session or job that does not exist and
# one that belongs to another user (or to nobody: unclaimed legacy data) get the same
# 404. The owner comes only from the verified desktop identity, never from the request.
def _require_owned_session(session_id: str) -> None:
    scope = current_scope()
    if not scope.enforced:
        return
    exists, owner = get_session_owner((session_id or "").strip())
    if not exists or not scope.allows(owner):
        raise not_found("Session")


def _require_owned_execution_job(job_id: str) -> None:
    scope = current_scope()
    if not scope.enforced:
        return
    row = get_execution_job_record(job_id)
    if not row or not scope.allows(row.get("user_id")):
        raise not_found("Execution job")


@router.get(
    "/auth-token",
    summary="Retrieve ephemeral local authorization token",
    description="Returns the active in-memory ephemeral token for authorized local frontend operations.",
)
def retrieve_auth_token():
    """
    Returns ephemeral authorization token to the local frontend.
    CORS restricts access strictly to local frontend development origins.
    """
    return {"token": get_auth_token()}


@router.post(
    "/select-folder",
    response_model=SelectFolderResponse,
    summary="Open native Windows folder picker",
    description="Opens the native Windows directory picker dialog and returns the selected directory path.",
)
def select_folder_dialog():
    """
    Opens native Windows folder selection dialog.
    FastAPI executes standard `def` endpoints in a threadpool worker.
    Revalidates selected folder against system folder and user profile root safety rules.
    """
    selected, folder_path, message = pick_folder_native()
    if selected and folder_path:
        try:
            validated = validate_folder_path(folder_path)
            folder_path = str(validated)
            folder_name = validated.name or str(validated)
        except ValueError as val_err:
            return SelectFolderResponse(
                selected=False,
                folder_path=None,
                folder_name=None,
                message=f"Selected folder is prohibited: {str(val_err)}",
            )
    else:
        folder_name = None

    return SelectFolderResponse(
        selected=selected,
        folder_path=folder_path,
        folder_name=folder_name,
        message=message,
    )


@router.get(
    "/quick-folders",
    response_model=QuickFoldersResponse,
    summary="Get user quick-access folders",
    description="Returns standard user directories (Downloads, Documents, Desktop, etc.) with existence status.",
)
def list_quick_folders():
    """
    Returns available personal user folders for fast one-click selection.
    """
    folders = get_quick_access_folders()
    return QuickFoldersResponse(folders=folders)


@router.post(
    "/scan",
    response_model=ScanResponse,
    summary="Scan folder (read-only)",
    description="Performs a safe, read-only scan of the selected folder. Categorizes files and computes duplicate detection & organization preview without modifying anything.",
)
def scan_directory(request: ScanRequest):
    """
    Validates folder safety and scans file metadata.
    FastAPI executes standard `def` endpoints in a threadpool worker, avoiding blocking the main thread.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty. Please select a folder to scan.",
        )

    try:
        result = scan_folder(
            folder_path=request.folder_path,
            include_subfolders=request.include_subfolders,
            detect_duplicates=request.detect_duplicates,
            generate_plan=request.generate_plan,
        )
        return result
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied accessing folder: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while scanning folder: {str(exc)}",
        )


@router.post(
    "/scan-jobs",
    response_model=ScanJobStartResponse,
    summary="Start asynchronous background folder scan job",
    description="Validates folder safety and starts a non-blocking background scan job with live progress polling.",
)
def create_scan_job(request: ScanRequest):
    """Starts a background folder scan job for responsive large-directory processing."""
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty. Please select a folder to scan.",
        )

    try:
        return start_scan_job(
            folder_path=request.folder_path,
            include_subfolders=request.include_subfolders,
            detect_duplicates=request.detect_duplicates,
            generate_plan=request.generate_plan,
        )
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied accessing folder: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while starting scan job: {str(exc)}",
        )


@router.get(
    "/scan-jobs/{job_id}",
    response_model=ScanJobStatusResponse,
    summary="Get live progress and results of a background scan job",
    description="Returns current traversal/hashing counts and the final ScanResponse once completed.",
)
def read_scan_job_status(job_id: str):
    """Polls status and progress of a running or completed background scan job."""
    status_resp = get_scan_job_status(job_id, owner=current_scope())
    if not status_resp:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Scan job '{job_id}' not found.",
        )
    return status_resp


@router.post(
    "/duplicates",
    response_model=DuplicateSummary,
    summary="Detect duplicate files via SHA-256",
    description="Computes SHA-256 hashes of candidate files sharing identical sizes and identifies duplicate groups.",
)
def get_duplicates(request: ScanRequest):
    """
    Analyzes duplicate files in the specified directory.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        scan_res = scan_folder(
            folder_path=request.folder_path,
            include_subfolders=request.include_subfolders,
            detect_duplicates=True,
            generate_plan=False,
        )
        return scan_res.duplicates or DuplicateSummary()
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied accessing folder: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while detecting duplicates: {str(exc)}",
        )


@router.post(
    "/preview-plan",
    response_model=OrganizationSummary,
    summary="Generate organization preview plan",
    description="Calculates proposed category destination paths and detects destination filename conflicts without moving any files.",
)
def get_organization_preview(request: ScanRequest):
    """
    Generates proposed organization entries for all scanned files.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        scan_res = scan_folder(
            folder_path=request.folder_path,
            include_subfolders=request.include_subfolders,
            detect_duplicates=False,
            generate_plan=True,
        )
        return scan_res.organization_plan or OrganizationSummary()
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied accessing folder: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while generating organization plan: {str(exc)}",
        )


# ─────────────────────────────────────────────────────────────────────
# Phase 3: Execution, Rollback & Transaction History Endpoints
# ─────────────────────────────────────────────────────────────────────

@router.post(
    "/execute",
    response_model=ExecuteResponse,
    summary="Execute approved file organization & duplicate quarantine",
    description="Moves approved files into category directories and safely quarantines approved duplicate copies.",
)
def execute_plan(
    request: ExecuteRequest,
    _token: str = Depends(verify_auth_token),
):
    """
    Executes approved organization plan after rigorous backend revalidation.
    Protected by ephemeral local API authorization token.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return execute_organization_plan(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred during organization execution: {str(exc)}",
        )


@router.post(
    "/review-duplicates/preview",
    response_model=DuplicateReviewPreviewResponse,
    summary="Preview duplicate moves to central Desktop\\Duplicates folder",
    description="Calculates proposed non-overwriting destinations inside the Windows Desktop\\Duplicates folder and verifies retained original protection without moving any files.",
)
def preview_duplicate_review(request: DuplicateReviewPreviewRequest):
    """
    Previews proposed duplicate moves into the review folder.
    Guarantees retained originals are protected and destinations do not collide.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return preview_duplicate_review_plan(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while generating duplicate review preview: {str(exc)}",
        )


@router.post(
    "/review-duplicates/execute",
    response_model=ExecuteResponse,
    summary="Execute moving duplicate files to central Desktop\\Duplicates folder",
    description="Safely moves approved duplicate copies into the single central Windows Desktop\\Duplicates folder with SHA-256 validation, collision protection, and transaction logging.",
)
def execute_duplicate_review(
    request: DuplicateReviewExecuteRequest,
    _token: str = Depends(verify_auth_token),
):
    """
    Executes moving duplicate copies into the dedicated review folder.
    Protected by ephemeral local API authorization token.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return execute_duplicate_review_plan(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while executing duplicate review moves: {str(exc)}",
        )


@router.post(
    "/review-empty/preview",
    response_model=EmptyReviewPreviewResponse,
    summary="Preview empty files & folders moves to Desktop\\Empty Section",
    description="Calculates non-overwriting destinations inside Desktop\\Empty Section\\Empty Files and Empty Folders without moving anything.",
)
def preview_empty_review(request: EmptyReviewPreviewRequest):
    """
    Previews proposed moves of zero-byte files and genuinely empty folders into Empty Section.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return preview_empty_review_plan(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while previewing Empty Section moves: {str(exc)}",
        )


@router.post(
    "/review-empty/execute",
    response_model=ExecuteResponse,
    summary="Execute moving empty files & folders to Desktop\\Empty Section",
    description="Safely moves approved zero-byte files and genuinely empty folders into Desktop\\Empty Section\\ with collision prevention and SQLite rollback logging.",
)
def execute_empty_review(
    request: EmptyReviewExecuteRequest,
    _token: str = Depends(verify_auth_token),
):
    """
    Executes moving approved empty files and empty folders into Empty Section.
    Protected by ephemeral local API authorization token.
    """
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return execute_empty_review_plan(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while executing Empty Section moves: {str(exc)}",
        )


@router.post(
    "/execute-jobs/organization",
    response_model=ExecutionJobStartResponse,
    summary="Start persistent background Normal Organization job",
    description="Asynchronously moves approved files into category directories (ORGANIZE_MOVE only; never touches duplicates or quarantine).",
)
def start_normal_organization_execution_job(
    request: NormalOrganizationExecuteRequest,
    _token: str = Depends(verify_auth_token),
):
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return start_normal_organization_job(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while starting organization job: {str(exc)}",
        )


@router.post(
    "/execute-jobs/duplicate-review",
    response_model=ExecutionJobStartResponse,
    summary="Start persistent background Duplicate Review job",
    description="Asynchronously moves approved duplicate copies into Desktop\\Duplicates with SHA-256 verification and retained-original protection.",
)
def start_duplicate_review_execution_job(
    request: DuplicateReviewExecuteRequest,
    _token: str = Depends(verify_auth_token),
):
    if not request.folder_path or not request.folder_path.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder path cannot be empty.",
        )

    try:
        return start_duplicate_review_job(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while starting duplicate review job: {str(exc)}",
        )


@router.get(
    "/execute-jobs",
    response_model=List[ExecutionJobStatusResponse],
    summary="List recent persistent background execution jobs",
)
def get_recent_execution_jobs(limit: int = 20):
    try:
        return list_execution_jobs(limit=limit, owner=current_scope())
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while listing execution jobs: {str(exc)}",
        )


@router.get(
    "/execute-jobs/{job_id}",
    response_model=ExecutionJobStatusResponse,
    summary="Poll background execution job status and progress",
)
def poll_execution_job(job_id: str):
    _require_owned_execution_job(job_id)
    job_status = get_execution_job_status(job_id, owner=current_scope())
    if not job_status:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution job '{job_id}' not found.",
        )
    return job_status


@router.post(
    "/execute-jobs/{job_id}/resume",
    response_model=ExecutionJobStartResponse,
    summary="Safely resume an interrupted or partially completed execution job",
    description="Replays only remaining uncompleted items from SQLite operation records without double-moving already moved files.",
)
def resume_execution_job_endpoint(
    job_id: str,
    _token: str = Depends(verify_auth_token),
):
    _require_owned_execution_job(job_id)
    try:
        return resume_execution_job(job_id)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while resuming execution job: {str(exc)}",
        )


@router.post(
    "/quarantine-recovery/preview",
    response_model=QuarantineRecoveryPreviewResponse,
    summary="Read-only preview for safely recovering legacy .TaskPilot_Quarantine files",
    description="Inspects files inside a legacy quarantine session, verifies SHA-256 integrity and retained copies, and previews Desktop\\Duplicates destinations without moving anything.",
)
def preview_quarantine_recovery_endpoint(request: QuarantineRecoveryPreviewRequest):
    if not request.session_id or not request.session_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session ID is required.",
        )
    _require_owned_session(request.session_id)

    try:
        return preview_quarantine_recovery_plan(request.session_id)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while previewing quarantine recovery: {str(exc)}",
        )


@router.post(
    "/rollback-jobs",
    response_model=ExecutionJobStartResponse,
    summary="Start persistent, resumable background rollback job",
    description="Asynchronously restores all completed un-reverted files in a session back to original locations with cumulative SQLite tracking and conflict skipping.",
)
def start_rollback_execution_job(
    request: RollbackRequest,
    _token: str = Depends(verify_auth_token),
):
    if not request.session_id or not request.session_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session ID is required for rollback.",
        )
    _require_owned_session(request.session_id)

    try:
        return start_rollback_job(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred while starting rollback job: {str(exc)}",
        )


@router.post(
    "/rollback",
    response_model=RollbackResponse,
    summary="Safely rollback an executed session",
    description="Reverts files from category or quarantine folders back to their original locations.",
)
def rollback_session_endpoint(
    request: RollbackRequest,
    _token: str = Depends(verify_auth_token),
):
    """
    Rolls back a previously completed organization session.
    Protected by ephemeral local API authorization token.
    """
    if not request.session_id or not request.session_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session ID is required for rollback.",
        )
    _require_owned_session(request.session_id)

    try:
        return rollback_session(request)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except PermissionError as perm_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied: {str(perm_err)}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred during rollback: {str(exc)}",
        )


@router.get(
    "/sessions",
    response_model=SessionHistoryResponse,
    summary="List past organization sessions",
    description="Returns recent organization sessions with their completion status and rollback eligibility.",
)
def list_sessions(limit: int = 20):
    """
    Retrieves recent organization sessions for audit and rollback.
    Automatically reconciles stale crashed IN_PROGRESS sessions safely.
    """
    scope = current_scope()
    reconcile_stale_sessions(active_job_session_ids=get_active_job_session_ids(), owner=scope)
    sessions = get_sessions(limit=limit, owner=scope)
    return SessionHistoryResponse(sessions=sessions)


@router.get(
    "/sessions/{session_id}",
    summary="Get details and operations of a specific session",
    description="Returns session metadata and itemized file operations.",
)
def get_session_info(session_id: str):
    """
    Retrieves detailed operation records for a specific session.
    """
    _require_owned_session(session_id)
    session = get_session(session_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found.",
        )
    records = get_session_records(session_id)
    return {
        "session": session,
        "records": records,
    }
