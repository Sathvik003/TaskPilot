"""Pydantic schemas for TaskPilot's File Converter API."""

from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field


class ConversionModeOption(BaseModel):
    id: str
    label: str
    description: str
    limitation_note: Optional[str] = None
    editable: bool = True
    default: bool = False


class ConversionTargetOption(BaseModel):
    target_format: str
    label: str
    short_label: str
    category: str
    supported: bool = True
    requires_optional: Optional[str] = None
    limitation_note: Optional[str] = None
    is_merge: bool = False
    mode_options: List[ConversionModeOption] = Field(default_factory=list)


class ConversionCapabilitiesResponse(BaseModel):
    default_destination: str
    optional_software: Dict[str, Any] = Field(default_factory=dict)
    python_libraries: Dict[str, bool] = Field(default_factory=dict)
    supported_extensions: List[str] = Field(default_factory=list)


class SelectFilesResponse(BaseModel):
    selected: bool
    files: List[Dict[str, Any]] = Field(default_factory=list)
    message: str


class SelectDestinationResponse(BaseModel):
    selected: bool
    destination_path: Optional[str] = None
    message: str


class InspectConversionRequest(BaseModel):
    file_paths: List[str] = Field(default_factory=list)


class InspectedConversionFile(BaseModel):
    original_path: str
    name: str
    extension: str
    source_format: str
    category: str
    size_bytes: int = 0
    size_formatted: str = "0 B"
    valid: bool = True
    error_message: Optional[str] = None
    supported_targets: List[str] = Field(default_factory=list)


class InspectConversionResponse(BaseModel):
    files: List[InspectedConversionFile] = Field(default_factory=list)
    compatible_targets: List[ConversionTargetOption] = Field(default_factory=list)
    valid_count: int = 0
    invalid_count: int = 0
    source_category: str = "Mixed"
    source_format_label: str = ""
    default_destination: str
    document_warnings: List[str] = Field(default_factory=list)


class StartConversionJobRequest(BaseModel):
    file_paths: List[str] = Field(..., min_length=1)
    target_format: str = Field(..., min_length=1, max_length=32)
    destination_dir: Optional[str] = None
    conversion_mode: Optional[str] = Field(default=None, max_length=64)


class ConversionItemStatus(BaseModel):
    index: int
    original_path: str
    original_name: str
    source_format: str
    target_format: str
    status: str  # QUEUED | PROCESSING | COMPLETED | FAILED | CANCELLED
    progress_pct: int = 0
    output_path: Optional[str] = None
    output_size_bytes: Optional[int] = None
    error_message: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    # PDF -> DOCX: evidence-based quality report (pdf_docx_quality.assess_docx) and companion
    # files such as the image-based exact-layout copy ({"path", "kind", "label"}).
    quality: Optional[Dict[str, Any]] = None
    extra_outputs: List[Dict[str, str]] = Field(default_factory=list)


class ConversionJobStatusResponse(BaseModel):
    job_id: str
    status: str  # QUEUED | PROCESSING | COMPLETED | PARTIALLY_COMPLETED | FAILED | CANCELLED
    target_format: str
    conversion_mode: Optional[str] = None
    destination_dir: str
    total_files: int
    completed_count: int = 0
    failed_count: int = 0
    cancelled_count: int = 0
    progress_pct: int = 0
    current_filename: Optional[str] = None
    current_source_format: Optional[str] = None
    current_target_format: Optional[str] = None
    phase_label: str = ""
    created_at: str
    updated_at: str
    items: List[ConversionItemStatus] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    error_message: Optional[str] = None


class ConversionHistoryEntry(BaseModel):
    id: int
    job_id: str
    original_filename: str
    original_path: str
    source_format: str
    target_format: str
    converted_at: str
    status: str
    output_path: Optional[str] = None
    output_dir: Optional[str] = None
    error_message: Optional[str] = None


class OpenOutputFolderRequest(BaseModel):
    folder_or_file_path: str = Field(..., min_length=1)


class ConversionPreviewResponse(BaseModel):
    exists: bool = True
    file_path: str
    filename: str
    extension: str
    size_bytes: int = 0
    size_formatted: str = "0 B"
    preview_type: str  # image | pdf | text | table | docx | metadata | missing
    mime_type: Optional[str] = None
    page_count: Optional[int] = None
    image_width: Optional[int] = None
    image_height: Optional[int] = None
    text_content: Optional[str] = None
    text_truncated: bool = False
    table_headers: List[str] = Field(default_factory=list)
    table_rows: List[List[str]] = Field(default_factory=list)
    total_table_rows: Optional[int] = None
    docx_paragraphs: List[str] = Field(default_factory=list)
    message: Optional[str] = None


class SaveAsRequest(BaseModel):
    source_output_path: str = Field(..., min_length=1)
    destination_path: Optional[str] = None
    confirm_overwrite: bool = False


class SaveAsResponse(BaseModel):
    saved: bool
    cancelled: bool = False
    needs_confirmation: bool = False
    destination_path: Optional[str] = None
    size_bytes: Optional[int] = None
    message: str
