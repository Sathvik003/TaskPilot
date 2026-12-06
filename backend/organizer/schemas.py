"""
TaskPilot File Organizer - Pydantic Request & Response Schemas
--------------------------------------------------------------
Provides validated, strictly typed models for:
- Folder picker interactions
- File scans and categorized summaries
- Duplicate detection (SHA-256)
- Organization previews and conflict detection
- Phase 3: Approval-based file movement execution
- Phase 3: Duplicate quarantine
- Phase 3: Transaction history and rollback
"""

from typing import List, Optional, Dict
from pydantic import BaseModel, Field


class SelectFolderResponse(BaseModel):
    """Result of opening the native Windows folder picker."""
    selected: bool = Field(..., description="Whether a folder was selected or dialog was cancelled")
    folder_path: Optional[str] = Field(default=None, description="Absolute normalized path to selected folder")
    folder_name: Optional[str] = Field(default=None, description="Basename of selected folder")
    message: str = Field(default="", description="Status or guidance message")


class QuickFolder(BaseModel):
    """Quick-access folder available on the user's system."""
    id: str = Field(..., description="Unique folder identifier (e.g., 'downloads')")
    name: str = Field(..., description="Display name of folder (e.g., 'Downloads')")
    path: str = Field(..., description="Resolved filesystem path")
    exists: bool = Field(..., description="Whether the folder currently exists on disk")


class QuickFoldersResponse(BaseModel):
    """List of safe quick-access folders (Downloads, Documents, Desktop)."""
    folders: List[QuickFolder] = Field(default_factory=list)


class ScanRequest(BaseModel):
    """Request payload to scan an explicitly selected folder."""
    folder_path: str = Field(..., description="Absolute path of the folder to scan")
    include_subfolders: bool = Field(default=True, description="Whether to scan child directories")
    detect_duplicates: bool = Field(default=True, description="Whether to analyze duplicates via SHA-256")
    generate_plan: bool = Field(default=True, description="Whether to compute organization preview")


class ScannedFile(BaseModel):
    """Metadata collected for an individual scanned file."""
    name: str = Field(..., description="File name including extension")
    path: str = Field(..., description="Full absolute path of the file")
    extension: str = Field(..., description="Lowercase file extension with leading dot")
    size_bytes: int = Field(..., description="Exact file size in bytes")
    size_formatted: str = Field(..., description="Human readable file size (e.g. 2.4 MB)")
    modified_date: str = Field(..., description="Formatted ISO timestamp of last modification")
    category: str = Field(..., description="Extension-based classification category")
    can_organize: bool = Field(default=True, description="Whether eligible for automatic category organization")
    organization_exclusion_reason: Optional[str] = Field(default=None, description="Reason if excluded from normal organization")
    exclusion_category: Optional[str] = Field(default=None, description="Exclusion category key for summary breakdown")
    can_detect_duplicates: bool = Field(default=True, description="Whether eligible to participate in SHA-256 duplicate detection")
    duplicate_exclusion_reason: Optional[str] = Field(default=None, description="Reason if excluded from duplicate detection")


class CategorySummary(BaseModel):
    """Aggregate statistics for a specific file category."""
    category: str = Field(..., description="Category name (e.g. 'Images', 'PDFs')")
    count: int = Field(..., description="Total count of files in this category")
    total_size_bytes: int = Field(..., description="Sum of file sizes in bytes")
    total_size_formatted: str = Field(..., description="Formatted sum of file sizes")


class ScanSummary(BaseModel):
    """Aggregate statistics for the entire scanned folder."""
    total_files: int = Field(..., description="Total number of valid files scanned")
    total_folders: int = Field(..., description="Total number of subfolders traversed")
    total_size_bytes: int = Field(..., description="Sum of all scanned file sizes in bytes")
    total_size_formatted: str = Field(..., description="Formatted sum of all file sizes")
    categories: List[CategorySummary] = Field(default_factory=list, description="Breakdown per category")


# --- Phase 2: Duplicate Detection Models ---

class DuplicateFile(BaseModel):
    """An individual file entry inside a duplicate group."""
    name: str = Field(..., description="File name")
    path: str = Field(..., description="Full absolute path of this file copy")
    extension: str = Field(..., description="File extension")
    size_bytes: int = Field(..., description="Exact file size in bytes")
    size_formatted: str = Field(..., description="Formatted size")
    modified_date: str = Field(..., description="ISO timestamp")
    category: str = Field(..., description="Category")
    is_suggested_retained: bool = Field(default=False, description="Whether this copy is recommended to keep")


class DuplicateGroup(BaseModel):
    """A cluster of files sharing the exact same SHA-256 hash."""
    group_id: str = Field(..., description="Unique identifier for this duplicate group")
    file_hash: str = Field(..., description="SHA-256 hash hex string")
    file_size_bytes: int = Field(..., description="Byte size of each identical file copy")
    file_size_formatted: str = Field(..., description="Formatted size of one copy")
    copy_count: int = Field(..., description="Total number of copies in this group")
    total_group_size_bytes: int = Field(..., description="Total disk space consumed by all copies")
    total_group_size_formatted: str = Field(..., description="Formatted total space consumed")
    reclaimable_size_bytes: int = Field(..., description="Space saved if only one copy is retained")
    reclaimable_size_formatted: str = Field(..., description="Formatted reclaimable space")
    suggested_retained_path: str = Field(..., description="Path of recommended retained file")
    recommendation_reason: str = Field(..., description="Explanation of retention recommendation")
    files: List[DuplicateFile] = Field(default_factory=list, description="List of all duplicate copies")


class DuplicateSummary(BaseModel):
    """Summary of all duplicate groups detected in the scanned folder."""
    total_duplicate_files: int = Field(default=0, description="Total files involved in duplicate groups")
    total_duplicate_groups: int = Field(default=0, description="Count of duplicate groups")
    redundant_copies_count: int = Field(default=0, description="Redundant copies beyond 1 per group")
    total_reclaimable_bytes: int = Field(default=0, description="Total bytes reclaimable")
    total_reclaimable_formatted: str = Field(default="0 B", description="Formatted total reclaimable space")
    excluded_empty_files_count: int = Field(default=0, description="Count of 0-byte files excluded from duplicate detection")
    participating_files_count: int = Field(default=0, description="Total readable non-empty files evaluated for duplicates")
    unreadable_files_count: int = Field(default=0, description="Candidate files skipped due to read/permission/modification errors during hashing")
    central_duplicates_path: Optional[str] = Field(default=None, description="Resolved central Desktop\\Duplicates review path")
    groups: List[DuplicateGroup] = Field(default_factory=list, description="All duplicate groups")


# --- Empty Files & Empty Folders Detection Models ---

class EmptyFileItem(BaseModel):
    """Metadata for a detected zero-byte file."""
    name: str
    path: str
    relative_path: str
    extension: str
    size_bytes: int = 0
    size_formatted: str = "0 B"
    modified_date: str
    category: str


class EmptyFolderItem(BaseModel):
    """Metadata for a detected genuinely empty directory."""
    name: str
    path: str
    relative_path: str
    modified_date: str
    nesting_depth: int = 1
    is_nested_parent: bool = False
    empty_subfolder_count: int = 0


class EmptySummary(BaseModel):
    """Summary of detected zero-byte files and empty directories."""
    total_empty_files: int = 0
    total_empty_folders: int = 0
    empty_section_path: Optional[str] = None
    empty_files_dir: Optional[str] = None
    empty_folders_dir: Optional[str] = None
    skipped_protected_count: int = 0
    empty_files: List[EmptyFileItem] = Field(default_factory=list)
    empty_folders: List[EmptyFolderItem] = Field(default_factory=list)


# --- Phase 2: Organization Preview Models ---

class OrganizationEntry(BaseModel):
    """Proposed organization plan entry for an individual scanned file."""
    original_path: str = Field(..., description="Current path on disk")
    filename: str = Field(..., description="File name")
    category: str = Field(..., description="Extension category")
    destination_folder: str = Field(..., description="Standardized destination subfolder name")
    proposed_destination_path: str = Field(..., description="Hypothetical organized path")
    proposed_action: str = Field(..., description="'MOVE', 'KEEP_IN_PLACE', 'CONFLICT', or 'EXCLUDE'")
    status: str = Field(..., description="'PENDING_MOVE', 'ALREADY_ORGANIZED', 'NAME_CONFLICT', or 'EXCLUDED_UNSAFE'")
    size_bytes: int = Field(..., description="File size in bytes")
    size_formatted: str = Field(..., description="Formatted file size")
    conflict_reason: Optional[str] = Field(default=None, description="Details if a naming collision or exclusion exists")
    exclusion_category: Optional[str] = Field(default=None, description="Safety exclusion reason category")


class OrganizationSummary(BaseModel):
    """Summary of the proposed organization plan."""
    total_files: int = Field(default=0, description="Total files analyzed in the plan")
    eligible_count: int = Field(default=0, description="Files eligible for normal organization")
    move_count: int = Field(default=0, description="Files that would be moved to category folders")
    already_organized_count: int = Field(default=0, description="Files already in appropriate category folders")
    conflict_count: int = Field(default=0, description="Files with filename collisions at destination")
    excluded_count: int = Field(default=0, description="Files excluded from normal organization for safety (apps, shortcuts, installed app dirs)")
    exclusion_breakdown: Dict[str, int] = Field(default_factory=dict, description="Breakdown of organization exclusions by reason category")
    destination_categories: Dict[str, str] = Field(default_factory=dict, description="Category-to-folder mapping")
    entries: List[OrganizationEntry] = Field(default_factory=list, description="Proposed entries")


# --- Background Scan Job Progress Models ---

class ScanJobStartResponse(BaseModel):
    """Initial response when starting an asynchronous background folder scan job."""
    job_id: str
    folder_path: str
    status: str = "RUNNING"
    message: str = "Background folder scan started."


class ScanJobStatusResponse(BaseModel):
    """Live progress snapshot and final ScanResponse for a background scan job."""
    job_id: str
    folder_path: str
    status: str = "RUNNING"  # 'RUNNING', 'COMPLETED', 'FAILED'
    phase: str = "initializing"
    phase_label: str = "Initializing scan..."
    files_discovered: int = 0
    folders_discovered: int = 0
    skipped_items: int = 0
    candidate_duplicate_files: int = 0
    hashed_files: int = 0
    duplicate_groups_found: int = 0
    elapsed_seconds: float = 0.0
    error: Optional[str] = None
    result: Optional["ScanResponse"] = None


# --- Background Execution Jobs & Recovery Schemas ---

class NormalOrganizationExecuteRequest(BaseModel):
    """Strict payload for normal file organization (category moves ONLY, no quarantine)."""
    folder_path: str = Field(..., description="Approved organization root directory")
    approved_moves: List[ApproveMoveItem] = Field(..., description="Approved category moves only")


class ExecutionJobStartResponse(BaseModel):
    """Immediate response returned when submitting a background execution or rollback job."""
    job_id: str
    job_type: str  # 'NORMAL_ORGANIZATION' | 'DUPLICATE_REVIEW' | 'EMPTY_SECTION' | 'ROLLBACK'
    session_id: str
    folder_path: str
    status: str = "RUNNING"
    already_exists: bool = False
    message: str = "Background execution job started."


class ExecutionJobStatusResponse(BaseModel):
    """Live progress snapshot and durable result for a background execution or rollback job."""
    job_id: str
    job_type: str
    session_id: str
    folder_path: str
    status: str = "RUNNING"  # RUNNING | COMPLETED | PARTIALLY_COMPLETED | PARTIALLY_ROLLED_BACK | ROLLED_BACK | FAILED | INTERRUPTED
    phase: str = "initializing"
    phase_label: str = "Preparing execution..."
    total_requested: int = 0
    processed_count: int = 0
    remaining_count: int = 0
    completed_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    items_per_second: float = 0.0
    elapsed_seconds: float = 0.0
    recent_errors: List[str] = Field(default_factory=list)
    can_resume: bool = False
    error: Optional[str] = None
    result: Optional["ExecuteResponse"] = None
    rollback_result: Optional["RollbackResponse"] = None


class QuarantineRecoveryPreviewRequest(BaseModel):
    """Request to safely analyze files inside a legacy .TaskPilot_Quarantine session."""
    session_id: str = Field(..., description="Session ID containing legacy QUARANTINE_MOVE records")


class QuarantineRecoveryEntry(BaseModel):
    """Analysis result for a single quarantined file."""
    original_path: str
    quarantined_path: str
    filename: str
    recorded_hash: Optional[str] = None
    current_hash: Optional[str] = None
    file_size_bytes: int = 0
    verified_retained_path: Optional[str] = None
    proposed_desktop_path: Optional[str] = None
    recovery_status: str  # 'ELIGIBLE_DESKTOP_DUPLICATE' | 'CHANGED_ON_DISK' | 'MISSING' | 'NO_RETAINED_COPY'
    reason: str


class QuarantineRecoveryPreviewResponse(BaseModel):
    """Read-only recovery preview for transferring safe quarantined copies to Desktop\\Duplicates."""
    session_id: str
    root_path: str
    quarantine_dir: str
    target_desktop_duplicates_dir: str
    total_quarantined_records: int = 0
    eligible_count: int = 0
    changed_count: int = 0
    missing_count: int = 0
    unretained_count: int = 0
    sample_eligible: List[QuarantineRecoveryEntry] = Field(default_factory=list)
    sample_blocked: List[QuarantineRecoveryEntry] = Field(default_factory=list)
    message: str = ""


# --- Complete Scan Response ---

class ScanResponse(BaseModel):
    """Complete scan response delivered to the frontend, including duplicates and plan."""
    folder_path: str = Field(..., description="The scanned root folder path")
    folder_name: str = Field(..., description="Basename of the scanned root folder")
    summary: ScanSummary = Field(..., description="Aggregated summary and category breakdown")
    files: List[ScannedFile] = Field(default_factory=list, description="Detailed list of scanned files")
    duplicates: Optional[DuplicateSummary] = Field(default=None, description="Duplicate detection analysis")
    empty_items: Optional[EmptySummary] = Field(default=None, description="Empty files and empty folders detected for Empty Section review")
    organization_plan: Optional[OrganizationSummary] = Field(default=None, description="Organization preview plan")
    skipped_items: int = Field(default=0, description="Count of inaccessible/permission-denied files safely skipped")
    message: str = Field(default="Scan completed successfully.")


# --- Phase 3: Approval-Based Execution Models ---

class ApproveMoveItem(BaseModel):
    """An explicitly approved file movement into a category directory."""
    original_path: str = Field(..., description="Source path of the file to move")
    category: str = Field(..., description="Target category for destination directory")
    expected_size_bytes: Optional[int] = Field(default=None, description="Expected size to revalidate")
    expected_modified_date: Optional[str] = Field(default=None, description="Expected timestamp to revalidate")


class ApproveQuarantineItem(BaseModel):
    """An explicitly approved duplicate file copy to quarantine."""
    original_path: str = Field(..., description="Source path of duplicate copy to quarantine")
    expected_hash: str = Field(
        ...,
        pattern=r"^[a-fA-F0-9]{64}$",
        description="Mandatory 64-character SHA-256 hex digest of the duplicate content",
    )
    expected_size_bytes: Optional[int] = Field(default=None, description="Expected size to revalidate")
    retained_copy_path: Optional[str] = Field(default=None, description="Path of verified companion copy to retain outside quarantine")
    is_retained_copy: bool = Field(default=False, description="Legacy advisory marker")
    override_retained: bool = Field(default=False, description="Legacy advisory flag")


class ExecuteRequest(BaseModel):
    """Payload to execute an approved organization plan."""
    folder_path: str = Field(..., description="Approved organization root directory")
    approved_moves: List[ApproveMoveItem] = Field(default_factory=list, description="List of approved moves")
    approved_quarantines: List[ApproveQuarantineItem] = Field(default_factory=list, description="List of approved quarantines")
    quarantine_folder_name: str = Field(
        default=".TaskPilot_Quarantine",
        min_length=1,
        max_length=128,
        description="Name of quarantine folder inside root",
    )
    quarantine_all_override_confirmation: Optional[str] = Field(
        default=None,
        description="Explicit confirmation token required if user intends to quarantine all copies of a duplicate group",
    )


class OperationResult(BaseModel):
    """Result of an individual file movement, quarantine, or review operation."""
    original_path: str
    destination_path: str
    operation_type: str = Field(..., description="'ORGANIZE_MOVE', 'QUARANTINE_MOVE', or 'DUPLICATE_REVIEW_MOVE'")
    status: str = Field(..., description="'COMPLETED', 'SKIPPED', or 'FAILED'")
    file_size_bytes: int = Field(default=0)
    message: str = Field(default="")


# --- Duplicate Review Folder Models ---

class ApproveDuplicateReviewItem(BaseModel):
    """An explicitly approved duplicate file copy to move to the Duplicates review folder."""
    original_path: str = Field(..., description="Source path of duplicate copy to review")
    expected_hash: str = Field(
        ...,
        pattern=r"^[a-fA-F0-9]{64}$",
        description="Mandatory 64-character SHA-256 hex digest of the duplicate content",
    )
    expected_size_bytes: Optional[int] = Field(default=None, description="Expected size to revalidate")
    retained_copy_path: Optional[str] = Field(default=None, description="Path of verified companion copy to retain outside review folder")
    group_id: Optional[str] = Field(default=None, description="Duplicate group ID")


class DuplicateReviewPreviewRequest(BaseModel):
    """Request to preview duplicate moves into the review folder."""
    folder_path: str = Field(..., description="Approved organization root directory")
    review_folder_name: str = Field(default="Duplicates", min_length=1, max_length=128, description="Name of review folder inside root")
    selected_duplicates: List[ApproveDuplicateReviewItem] = Field(default_factory=list, description="Selected duplicate copies to move")


class DuplicateReviewPreviewEntry(BaseModel):
    """An itemized preview entry for a duplicate file being moved to the review folder."""
    original_path: str
    filename: str
    proposed_destination_path: str
    file_hash: str
    size_bytes: int
    size_formatted: str
    retained_copy_path: Optional[str] = None
    is_retained_copy: bool = False
    can_move: bool = True
    conflict_reason: Optional[str] = None


class DuplicateReviewPreviewResponse(BaseModel):
    """Structured preview of duplicate file moves into the review folder."""
    root_path: str
    desktop_path: Optional[str] = None
    review_folder_path: str
    review_folder_name: str
    entries: List[DuplicateReviewPreviewEntry] = Field(default_factory=list)
    total_selected: int = 0
    eligible_moves_count: int = 0
    conflicts_count: int = 0
    retained_copies_protected: int = 0


class DuplicateReviewExecuteRequest(BaseModel):
    """Payload to execute an approved duplicate review move plan."""
    folder_path: str = Field(..., description="Approved organization root directory")
    approved_duplicates: List[ApproveDuplicateReviewItem] = Field(..., description="List of approved duplicate copies to move")
    review_folder_name: str = Field(
        default="Duplicates",
        min_length=1,
        max_length=128,
        description="Name of review folder inside root",
    )


# --- Empty Section Review Models ---

class ApproveEmptyFileItem(BaseModel):
    """An explicitly approved zero-byte file to move to Empty Section/Empty Files."""
    original_path: str = Field(..., description="Source path of zero-byte file")
    expected_size_bytes: int = Field(default=0, description="Must be 0 bytes")
    expected_modified_date: Optional[str] = Field(default=None, description="Expected ISO modification timestamp")


class ApproveEmptyFolderItem(BaseModel):
    """An explicitly approved genuinely empty folder to move to Empty Section/Empty Folders."""
    original_path: str = Field(..., description="Source path of empty folder")
    relative_path: Optional[str] = Field(default=None, description="Relative path from scanned root for structure reconstruction")


class EmptyReviewPreviewRequest(BaseModel):
    """Request to preview moving empty files and empty folders to Desktop\\Empty Section."""
    folder_path: str = Field(..., description="Approved organization root directory")
    selected_empty_files: List[ApproveEmptyFileItem] = Field(default_factory=list)
    selected_empty_folders: List[ApproveEmptyFolderItem] = Field(default_factory=list)


class EmptyReviewPreviewEntry(BaseModel):
    """An itemized preview entry for an empty file or empty folder move."""
    item_type: str = Field(..., description="'EMPTY_FILE' or 'EMPTY_FOLDER'")
    name: str
    original_path: str
    relative_path: str
    proposed_destination_path: str
    size_bytes: int = 0
    size_formatted: str = "0 B"
    can_move: bool = True
    conflict_reason: Optional[str] = None


class EmptyReviewPreviewResponse(BaseModel):
    """Structured preview of moves into Desktop\\Empty Section."""
    root_path: str
    desktop_path: Optional[str] = None
    empty_section_path: str
    empty_files_dir: str
    empty_folders_dir: str
    entries: List[EmptyReviewPreviewEntry] = Field(default_factory=list)
    total_selected: int = 0
    eligible_files_count: int = 0
    eligible_folders_count: int = 0
    eligible_moves_count: int = 0
    conflicts_count: int = 0


class EmptyReviewExecuteRequest(BaseModel):
    """Payload to execute approved empty file and empty folder moves into Empty Section."""
    folder_path: str = Field(..., description="Approved organization root directory")
    approved_empty_files: List[ApproveEmptyFileItem] = Field(default_factory=list)
    approved_empty_folders: List[ApproveEmptyFolderItem] = Field(default_factory=list)


class ExecuteResponse(BaseModel):
    """Summary result of executing the organization session."""
    session_id: str = Field(..., description="Unique transaction session ID")
    root_path: str = Field(..., description="Organization root directory")
    status: str = Field(..., description="'COMPLETED', 'PARTIALLY_COMPLETED', 'SKIPPED', or 'FAILED'")
    total_requested: int = Field(..., description="Total items approved for execution")
    completed_count: int = Field(..., description="Count of successfully moved files")
    skipped_count: int = Field(..., description="Count of safely skipped files")
    failed_count: int = Field(..., description="Count of failed operations")
    operations: List[OperationResult] = Field(default_factory=list, description="Individual operation results")
    message: str = Field(default="")


# --- Phase 3: Rollback Models ---

class RollbackRequest(BaseModel):
    """Request to safely roll back an executed session."""
    session_id: str = Field(..., description="Session ID to roll back")


class RollbackItemResult(BaseModel):
    """Result of reverting an individual file operation."""
    original_path: str
    current_path: str
    status: str = Field(..., description="'RESTORED', 'SKIPPED', or 'FAILED'")
    message: str = Field(default="")


class RollbackResponse(BaseModel):
    """Summary result of a rollback operation."""
    session_id: str = Field(..., description="Session ID")
    status: str = Field(..., description="'ROLLED_BACK', 'PARTIALLY_ROLLED_BACK', or 'NOTHING_TO_ROLLBACK'")
    restored_count: int = Field(..., description="Files returned to original locations in this run")
    skipped_count: int = Field(default=0, description="Files safely skipped (e.g., destination conflict)")
    failed_count: int = Field(..., description="Files that could not be restored due to integrity or I/O failure")
    cumulative_rolled_back_count: Optional[int] = Field(
        default=None,
        description="Cumulative total of restored records in the session across all runs",
    )
    operations: List[RollbackItemResult] = Field(default_factory=list, description="Individual rollback results")
    message: str = Field(default="")


# --- Phase 3: History Models ---

class SessionHistoryItem(BaseModel):
    """Overview of a past organization session."""
    session_id: str
    root_path: str
    created_at: str
    status: str
    total_requested: int
    completed_count: int
    skipped_count: int
    failed_count: int
    rolled_back_count: int
    can_rollback: bool


class SessionHistoryResponse(BaseModel):
    """List of recent organization sessions."""
    sessions: List[SessionHistoryItem] = Field(default_factory=list)
