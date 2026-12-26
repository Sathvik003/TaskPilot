"""
TaskPilot Isolated File Conversion Service
------------------------------------------
Provides safe, non-destructive, offline-first file conversion backed by Pillow, PyMuPDF,
python-docx, openpyxl, and optional LibreOffice headless (`soffice`).

Safety invariants:
- Never modifies or deletes original input files.
- Never overwrites destination files (collision-safe naming + atomic rename).
- Stages all outputs via temporary files and verifies output readability before finalizing.
- Maintains isolated SQLite conversion history (`taskpilot_conversions.db`) separate from
  TaskPilot organizer/rollback databases.
"""

import csv
import html
import json
import os
import sys
import re
import shutil
import sqlite3
import subprocess
import threading
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from local_data.authz import UNSCOPED, OwnerScope
from local_data.identity import current_local_user_id
from local_data.migrations import CONVERSION, ensure_ownership_schema
from organizer.utils import (
    format_size,
    has_alternate_data_stream,
    has_trailing_dots_or_spaces,
    is_device_or_unsafe_path,
    is_symlink_or_junction,
    is_unc_path,
    is_windows_reserved_name,
)

from .conversion_schemas import (
    ConversionCapabilitiesResponse,
    ConversionHistoryEntry,
    ConversionItemStatus,
    ConversionJobStatusResponse,
    ConversionModeOption,
    ConversionPreviewResponse,
    ConversionTargetOption,
    InspectConversionResponse,
    InspectedConversionFile,
    SaveAsResponse,
)
from .conversion_validators import (
    EXECUTABLE_AND_SCRIPT_EXTS,
    _is_forbidden_system_path,
    allocate_collision_safe_output_path,
    finalize_temp_output_no_overwrite,
    get_default_converted_dir,
    make_temp_output_path,
    validate_conversion_destination_dir,
    validate_conversion_source_file,
)

DEFAULT_CONVERSION_DB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "taskpilot_conversions.db",
)

_DB_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_CONVERSION_JOBS: Dict[str, Dict[str, Any]] = {}

RASTER_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
VECTOR_IMAGE_EXTS = {".svg"}
IMAGE_EXTS = RASTER_IMAGE_EXTS | VECTOR_IMAGE_EXTS
PDF_EXTS = {".pdf"}
WORD_EXTS = {".docx"}
SPREADSHEET_EXTS = {".xlsx", ".xlsm", ".csv"}
TEXT_EXTS = {".txt", ".md", ".log"}
MARKUP_EXTS = {".html", ".htm", ".json", ".xml"}
PRESENTATION_EXTS = {".pptx", ".ppt"}

ALL_SUPPORTED_SOURCE_EXTS = sorted(
    IMAGE_EXTS | PDF_EXTS | WORD_EXTS | SPREADSHEET_EXTS | TEXT_EXTS | MARKUP_EXTS | PRESENTATION_EXTS
)


def _find_libreoffice_binary() -> Optional[str]:
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found
    if os.name == "nt":
        for win_path in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if os.path.isfile(win_path):
                return win_path
    elif sys.platform == "darwin":
        # The macOS app bundle does not put soffice on PATH.
        for mac_path in (
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
            os.path.expanduser("~/Applications/LibreOffice.app/Contents/MacOS/soffice"),
        ):
            if os.path.isfile(mac_path):
                return mac_path
    return None


def _find_tesseract_binary() -> Optional[str]:
    found = shutil.which("tesseract")
    if found:
        return found
    if os.name == "nt":
        for win_path in (
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ):
            if os.path.isfile(win_path):
                return win_path
    elif sys.platform == "darwin":
        for mac_path in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"):
            if os.path.isfile(mac_path):
                return mac_path
    return None


def _detect_libraries() -> Dict[str, bool]:
    libs = {}
    for key, mod_name in (
        ("pillow", "PIL.Image"),
        ("pymupdf", "pymupdf"),
        ("pdf2docx", "pdf2docx"),
        ("python_docx", "docx"),
        ("openpyxl", "openpyxl"),
        ("python_pptx", "pptx"),
    ):
        try:
            __import__(mod_name)
            libs[key] = True
        except Exception:
            libs[key] = False
    return libs


_LIBRARY_MODULES = (
    ("pillow", "PIL"),
    ("pymupdf", "pymupdf"),
    ("pdf2docx", "pdf2docx"),
    ("python_docx", "docx"),
    ("openpyxl", "openpyxl"),
    ("python_pptx", "pptx"),
)
_LIBRARY_PRESENCE: Optional[Dict[str, bool]] = None


def _library_presence() -> Dict[str, bool]:
    """Which conversion libraries are installed, found WITHOUT importing them.

    File inspection only needs to know what is installed. Importing every library to find
    out (as _detect_libraries does) loads pdf2docx, and with it OpenCV and NumPy, into the
    calling process on every inspection: on the 512 MB cloud instance that is the API
    process itself. Each file's own parser is imported only when that file is inspected.
    Cached for the life of the process (installed packages do not change while it runs).
    """
    global _LIBRARY_PRESENCE
    if _LIBRARY_PRESENCE is None:
        import importlib.util

        found: Dict[str, bool] = {}
        for key, mod_name in _LIBRARY_MODULES:
            try:
                found[key] = importlib.util.find_spec(mod_name) is not None
            except (ImportError, ValueError):
                found[key] = False
        _LIBRARY_PRESENCE = found
    return dict(_LIBRARY_PRESENCE)


def get_conversion_capabilities(desktop_override: Optional[str] = None) -> ConversionCapabilitiesResponse:
    libs = _detect_libraries()
    soffice = _find_libreoffice_binary()
    tesseract = _find_tesseract_binary()
    return ConversionCapabilitiesResponse(
        default_destination=get_default_converted_dir(desktop_override=desktop_override),
        optional_software={
            "libreoffice": {
                "installed": bool(soffice),
                "path": soffice,
                "enables": ["DOCX -> PDF (exact styling)", "PPTX -> PDF (exact layout)", "PPT -> PPTX / PDF", "XLSX -> PDF (exact layout)"],
            },
            "ocr": {
                "installed": bool(tesseract),
                "path": tesseract,
                "enables": ["Scanned PDF -> Editable DOCX OCR reconstruction"],
            },
            "svg_vectorizer": {
                "installed": False,
                "path": None,
                "enables": ["Image -> SVG Trace (requires vtracer or potrace)"],
            },
        },
        python_libraries=libs,
        supported_extensions=ALL_SUPPORTED_SOURCE_EXTS,
    )


# ---------------------------------------------------------------------------
# Isolated SQLite Persistence (taskpilot_conversions.db)
# ---------------------------------------------------------------------------

def _get_conv_db(db_path: Optional[str] = None) -> sqlite3.Connection:
    target = db_path or os.environ.get("TASKPILOT_CONVERSION_DB_PATH") or DEFAULT_CONVERSION_DB_PATH
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    with _DB_LOCK:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversion_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                original_path TEXT NOT NULL,
                source_format TEXT NOT NULL,
                target_format TEXT NOT NULL,
                converted_at TEXT NOT NULL,
                status TEXT NOT NULL,
                output_path TEXT,
                output_dir TEXT,
                error_message TEXT
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversion_jobs (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                target_format TEXT NOT NULL,
                destination_dir TEXT NOT NULL,
                total_files INTEGER NOT NULL,
                completed_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                cancelled_count INTEGER NOT NULL DEFAULT 0,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                phase_label TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                items_json TEXT NOT NULL,
                error_message TEXT
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_hist_date ON conversion_history(id DESC);"
        )
        conn.commit()
        # Phase 2A: nullable user_id ownership (verified backup first when data exists).
        try:
            ensure_ownership_schema(conn, target, CONVERSION)
        except Exception:
            conn.close()
            raise
    return conn


def _save_history_entry(
    *,
    job_id: str,
    original_filename: str,
    original_path: str,
    source_format: str,
    target_format: str,
    status: str,
    output_path: Optional[str],
    output_dir: Optional[str],
    error_message: Optional[str],
    db_path: Optional[str] = None,
) -> None:
    if status == "COMPLETED":
        if not output_path or not os.path.exists(output_path):
            raise OSError("Refused to record COMPLETED conversion without verified output path.")

    now_iso = datetime.now(timezone.utc).isoformat()
    conn = _get_conv_db(db_path)
    try:
        with _DB_LOCK:
            conn.execute(
                """
                INSERT INTO conversion_history (
                    job_id, original_filename, original_path, source_format, target_format,
                    converted_at, status, output_path, output_dir, error_message, user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          (SELECT user_id FROM conversion_jobs WHERE job_id = ?))
                """,
                (
                    job_id,
                    original_filename,
                    original_path,
                    source_format,
                    target_format,
                    now_iso,
                    status,
                    output_path,
                    output_dir,
                    error_message,
                    job_id,  # ownership is inherited from the conversion job
                ),
            )
            conn.commit()
    finally:
        conn.close()


def _upsert_job_record(job: Dict[str, Any], db_path: Optional[str] = None) -> None:
    conn = _get_conv_db(db_path)
    try:
        with _DB_LOCK:
            conn.execute(
                """
                INSERT OR REPLACE INTO conversion_jobs (
                    job_id, status, target_format, destination_dir, total_files,
                    completed_count, failed_count, cancelled_count, progress_pct,
                    phase_label, created_at, updated_at, items_json, error_message, user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          COALESCE(?, (SELECT user_id FROM conversion_jobs WHERE job_id = ?)))
                """,
                (
                    job["job_id"],
                    job["status"],
                    job["target_format"],
                    job["destination_dir"],
                    job["total_files"],
                    job["completed_count"],
                    job["failed_count"],
                    job["cancelled_count"],
                    job["progress_pct"],
                    job["phase_label"],
                    job["created_at"],
                    job["updated_at"],
                    json.dumps(job["items"]),
                    job.get("error_message"),
                    # Phase 2A: the owner captured when the job started (request thread).
                    # Never clears an owner already stored (e.g. claimed while running).
                    job.get("user_id"),
                    job["job_id"],
                ),
            )
            conn.commit()
    finally:
        conn.close()


def list_conversion_history(
    limit: int = 50, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> List[ConversionHistoryEntry]:
    """Recent conversion history (Phase 2B: only `owner`'s entries when enforced)."""
    conn = _get_conv_db(db_path)
    clause, params = owner.sql("user_id")
    try:
        rows = conn.execute(
            f"""
            SELECT id, job_id, original_filename, original_path, source_format, target_format,
                   converted_at, status, output_path, output_dir, error_message
            FROM conversion_history
            WHERE 1 = 1{clause}
            ORDER BY id DESC
            LIMIT ?
            """,
            (*params, max(1, min(limit, 200))),
        ).fetchall()
        return [ConversionHistoryEntry(**dict(r)) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Source Validation & Dynamic Target Matrix
# ---------------------------------------------------------------------------

def _read_text_with_fallback(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _detect_tabular_text_delimiter(raw_text: str) -> Optional[str]:
    non_empty = [ln for ln in (raw_text or "").splitlines() if ln.strip()][:50]
    if len(non_empty) < 2:
        return None
    for delim in ("\t", ","):
        counts = []
        ok = True
        for ln in non_empty:
            if delim not in ln:
                ok = False
                break
            row = next(csv.reader([ln], delimiter=delim), [])
            if len(row) < 2:
                ok = False
                break
            counts.append(len(row))
        if ok and len(set(counts)) == 1 and counts[0] >= 2:
            return delim
    return None


def _is_tabular_json(parsed: Any) -> bool:
    if not isinstance(parsed, list) or len(parsed) == 0:
        return False
    if all(isinstance(item, dict) for item in parsed):
        return any(len(item) > 0 for item in parsed)
    if all(isinstance(item, list) and len(item) >= 1 for item in parsed):
        return all(not any(isinstance(cell, (dict, list)) for cell in item) for item in parsed)
    return False


def _safe_parse_xml(raw_text: str) -> ET.Element:
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", raw_text or "", re.IGNORECASE):
        raise ValueError("XML files containing DOCTYPE or ENTITY declarations are rejected for security.")
    return ET.fromstring(raw_text)


def _xml_element_to_dict(elem: ET.Element) -> Any:
    children = list(elem)
    node: Dict[str, Any] = {}
    if elem.attrib:
        node["@attributes"] = dict(elem.attrib)
    text_val = (elem.text or "").strip()
    if not children:
        if node:
            if text_val:
                node["#text"] = text_val
            return node
        return text_val
    grouped: Dict[str, Any] = {}
    for child in children:
        tag = child.tag.split("}", 1)[-1]
        val = _xml_element_to_dict(child)
        if tag in grouped:
            if not isinstance(grouped[tag], list):
                grouped[tag] = [grouped[tag]]
            grouped[tag].append(val)
        else:
            grouped[tag] = val
    if text_val:
        grouped["#text"] = text_val
    node.update(grouped)
    return node


class _SafeHTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.text_parts: List[str] = []
        self.md_parts: List[str] = []
        self.in_heading: Optional[int] = None
        self.link_href: Optional[str] = None
        self.link_text: List[str] = []
        self.in_li = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        attr_map = dict(attrs)
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            lvl = int(t[1])
            self.in_heading = lvl
            self.text_parts.append("\n")
            self.md_parts.append(f"\n{'#' * lvl} ")
        elif t in ("p", "div", "section", "article", "header", "footer", "blockquote"):
            self.text_parts.append("\n")
            self.md_parts.append("\n> " if t == "blockquote" else "\n")
        elif t == "br":
            self.text_parts.append("\n")
            self.md_parts.append("  \n")
        elif t == "li":
            self.in_li = True
            self.text_parts.append("\n• ")
            self.md_parts.append("\n- ")
        elif t == "tr":
            self.text_parts.append("\n")
            self.md_parts.append("\n| ")
        elif t in ("td", "th"):
            pass
        elif t == "a":
            self.link_href = attr_map.get("href") or ""
            self.link_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.in_heading = None
            self.text_parts.append("\n")
            self.md_parts.append("\n")
        elif t in ("p", "div", "section", "article", "tr"):
            self.text_parts.append("\n")
            self.md_parts.append("\n")
        elif t in ("td", "th"):
            self.text_parts.append("\t")
            self.md_parts.append(" | ")
        elif t == "li":
            self.in_li = False
        elif t == "a":
            label = "".join(self.link_text).strip()
            href = (self.link_href or "").strip()
            if label and href and not href.lower().startswith("javascript:"):
                self.md_parts.append(f"[{label}]({href})")
            elif label:
                self.md_parts.append(label)
            self.link_href = None
            self.link_text = []

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.link_href is not None:
            self.link_text.append(data)
            self.text_parts.append(data)
        else:
            self.text_parts.append(data)
            self.md_parts.append(data)


def _html_to_text_and_md(raw_html: str) -> Tuple[str, str]:
    parser = _SafeHTMLTextExtractor()
    parser.feed(raw_html or "")
    parser.close()
    txt = re.sub(r"\n{3,}", "\n\n", "".join(parser.text_parts)).strip()
    md = re.sub(r"\n{3,}", "\n\n", "".join(parser.md_parts)).strip()
    return txt or "(Empty HTML text)", md or "(Empty HTML content)"


def _markdown_to_plain_text(md_text: str) -> str:
    out_lines: List[str] = []
    for line in (md_text or "").splitlines():
        cleaned = re.sub(r"^#{1,6}\s+", "", line)
        cleaned = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", cleaned)
        cleaned = re.sub(r"(\*\*|__|\*|_|`)", "", cleaned)
        out_lines.append(cleaned)
    return "\n".join(out_lines).strip()


def _markdown_to_html(md_text: str, title: str) -> str:
    body_parts: List[str] = []
    in_code = False
    in_list = False
    for raw_line in (md_text or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            if in_list:
                body_parts.append("</ul>")
                in_list = False
            if in_code:
                body_parts.append("</code></pre>")
                in_code = False
            else:
                body_parts.append("<pre><code>")
                in_code = True
            continue
        if in_code:
            body_parts.append(html.escape(raw_line))
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading_match:
            if in_list:
                body_parts.append("</ul>")
                in_list = False
            lvl = len(heading_match.group(1))
            body_parts.append(f"<h{lvl}>{html.escape(heading_match.group(2))}</h{lvl}>")
            continue

        list_match = re.match(r"^[-*+]\s+(.*)$", stripped)
        if list_match:
            if not in_list:
                body_parts.append("<ul>")
                in_list = True
            body_parts.append(f"<li>{html.escape(list_match.group(1))}</li>")
            continue

        if in_list:
            body_parts.append("</ul>")
            in_list = False
        if not stripped:
            continue
        safe = html.escape(raw_line)
        safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
        safe = re.sub(r"`([^`]+?)`", r"<code>\1</code>", safe)
        body_parts.append(f"<p>{safe}</p>")

    if in_list:
        body_parts.append("</ul>")
    if in_code:
        body_parts.append("</code></pre>")
    return _wrap_clean_html_document(title, "\n".join(body_parts) or "<p>(Empty document)</p>")


def _wrap_clean_html_document(title: str, body_html: str) -> str:
    safe_title = html.escape(title or "Converted Document")
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\" />\n"
        f"<title>{safe_title}</title>\n"
        "<style>"
        "body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:900px;margin:2rem auto;padding:0 1.25rem;color:#111827;line-height:1.6;}"
        "table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:0.9rem;}"
        "th,td{border:1px solid #d1d5db;padding:6px 10px;text-align:left;}"
        "th{background:#f3f4f6;font-weight:600;}"
        "pre{background:#f8fafc;border:1px solid #e2e8f0;padding:12px;border-radius:8px;overflow:auto;}"
        "</style>\n</head>\n<body>\n"
        f"{body_html}\n</body>\n</html>\n"
    )


def _table_rows_to_html(headers: List[str], rows: List[List[Any]], title: str) -> str:
    parts = [f"<h1>{html.escape(title)}</h1>", "<table>"]
    if headers:
        parts.append("<thead><tr>" + "".join(f"<th>{html.escape(str(h))}</th>" for h in headers) + "</tr></thead>")
    parts.append("<tbody>")
    for row in rows:
        parts.append("<tr>" + "".join(f"<td>{html.escape('' if v is None else str(v))}</td>" for v in row) + "</tr>")
    parts.append("</tbody></table>")
    return _wrap_clean_html_document(title, "\n".join(parts))


def _validate_svg_safe(resolved_path: str) -> None:
    raw_svg = _read_text_with_fallback(resolved_path)
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", raw_svg, re.IGNORECASE):
        raise ValueError("SVG files containing DOCTYPE or ENTITY declarations are rejected for security.")
    if "<svg" not in raw_svg.lower():
        raise ValueError("SVG file does not contain a valid <svg> element.")
    import pymupdf as fitz

    doc = fitz.open(resolved_path)
    try:
        if doc.page_count <= 0:
            raise ValueError("SVG produced zero renderable pages.")
        pix = doc.load_page(0).get_pixmap()
        if pix.width <= 0 or pix.height <= 0:
            raise ValueError("SVG has zero dimensions.")
    finally:
        doc.close()


def _categorize_and_validate_content(resolved_path: str) -> Tuple[str, str, str, List[str]]:
    """
    Validates file readability with its parser and returns:
    (source_format_upper, category_label, err_or_empty, supported_target_keys)
    """
    ext = os.path.splitext(resolved_path)[1].lower()
    src_fmt = ext.lstrip(".").upper() or "FILE"
    libs = _library_presence()
    has_soffice = bool(_find_libreoffice_binary())

    if ext in RASTER_IMAGE_EXTS:
        if not libs.get("pillow"):
            return src_fmt, "Image", "Pillow image engine is unavailable.", []
        try:
            from PIL import Image

            with Image.open(resolved_path) as img:
                img.verify()
        except Exception as exc:
            return src_fmt, "Image", f"Image file appears corrupted or unreadable ({exc}).", []

        norm_fmt = "JPG" if src_fmt == "JPEG" else src_fmt
        targets = [t for t in ("PNG", "JPG", "WEBP", "GIF", "BMP", "PDF") if t != norm_fmt]
        return norm_fmt, "Image", "", targets

    if ext in VECTOR_IMAGE_EXTS:
        if not (libs.get("pymupdf") and libs.get("pillow")):
            return "SVG", "Image", "PyMuPDF SVG engine is unavailable.", []
        try:
            _validate_svg_safe(resolved_path)
        except Exception as exc:
            return "SVG", "Image", f"SVG file appears invalid or unsafe ({exc}).", []
        return "SVG", "Image", "", ["PNG", "JPG", "WEBP", "PDF"]

    if ext in PDF_EXTS:
        if not libs.get("pymupdf"):
            return "PDF", "PDF", "PyMuPDF PDF engine is unavailable.", []
        try:
            import pymupdf as fitz

            doc = fitz.open(resolved_path)
            try:
                if doc.needs_pass or doc.is_encrypted:
                    return "PDF", "PDF", "Password-protected / encrypted PDFs cannot be converted safely.", []
                if doc.page_count <= 0:
                    return "PDF", "PDF", "PDF contains zero readable pages.", []
            finally:
                doc.close()
        except Exception as exc:
            return "PDF", "PDF", f"PDF appears corrupted or unreadable ({exc}).", []

        targets = ["TXT", "PNG", "JPG", "WEBP"]
        if libs.get("python_docx"):
            targets.append("DOCX")
        return "PDF", "PDF", "", targets

    if ext in WORD_EXTS:
        if not libs.get("python_docx"):
            return "DOCX", "Word Document", "python-docx engine is unavailable.", []
        try:
            import docx

            docx.Document(resolved_path)
        except Exception as exc:
            return "DOCX", "Word Document", f"Word document appears corrupted or unreadable ({exc}).", []

        targets = ["TXT", "MD", "HTML"]
        if has_soffice or libs.get("pymupdf"):
            targets.append("PDF")
        return "DOCX", "Word Document", "", targets

    if ext in SPREADSHEET_EXTS:
        if ext in (".xlsx", ".xlsm"):
            if not libs.get("openpyxl"):
                return src_fmt, "Spreadsheet", "openpyxl engine is unavailable.", []
            try:
                import openpyxl

                wb = openpyxl.load_workbook(resolved_path, read_only=True, data_only=True)
                wb.close()
            except Exception as exc:
                return src_fmt, "Spreadsheet", f"Spreadsheet appears corrupted or encrypted ({exc}).", []
            targets = ["CSV", "TXT", "JSON", "HTML"]
            if has_soffice or libs.get("pymupdf"):
                targets.append("PDF")
            return src_fmt, "Spreadsheet", "", targets

        if ext == ".csv":
            try:
                _read_text_with_fallback(resolved_path)
            except Exception as exc:
                return "CSV", "Spreadsheet", f"CSV file could not be read ({exc}).", []
            targets = ["TXT", "JSON", "HTML"]
            if libs.get("openpyxl"):
                targets.append("XLSX")
            if libs.get("pymupdf"):
                targets.append("PDF")
            return "CSV", "Spreadsheet", "", targets

    if ext in TEXT_EXTS:
        try:
            raw_text = _read_text_with_fallback(resolved_path)
        except Exception as exc:
            return src_fmt, "Text Document", f"Text file could not be read ({exc}).", []

        targets: List[str] = []
        if ext == ".txt":
            targets.extend(["MD", "HTML"])
            if libs.get("pymupdf"):
                targets.append("PDF")
            if libs.get("python_docx"):
                targets.append("DOCX")
            if _detect_tabular_text_delimiter(raw_text) is not None:
                targets.append("CSV")
        elif ext == ".md":
            targets.extend(["TXT", "HTML"])
            if libs.get("pymupdf"):
                targets.append("PDF")
            if libs.get("python_docx"):
                targets.append("DOCX")
        elif ext == ".log":
            targets.append("TXT")
            if libs.get("pymupdf"):
                targets.append("PDF")
        return src_fmt, "Text Document", "", targets

    if ext in MARKUP_EXTS:
        try:
            raw_text = _read_text_with_fallback(resolved_path)
        except Exception as exc:
            return src_fmt, "Markup / Data", f"File could not be read ({exc}).", []

        if ext in (".html", ".htm"):
            return "HTML", "Markup / Data", "", ["TXT", "MD"]
        if ext == ".json":
            try:
                parsed = json.loads(raw_text)
            except Exception as exc:
                return "JSON", "Markup / Data", f"Invalid JSON syntax ({exc}).", []
            targets = ["TXT"]
            if _is_tabular_json(parsed):
                targets.append("CSV")
                if libs.get("openpyxl"):
                    targets.append("XLSX")
            return "JSON", "Markup / Data", "", targets
        if ext == ".xml":
            try:
                _safe_parse_xml(raw_text)
            except Exception as exc:
                return "XML", "Markup / Data", f"Invalid or unsafe XML ({exc}).", []
            return "XML", "Markup / Data", "", ["TXT", "JSON"]

    if ext in PRESENTATION_EXTS:
        if ext == ".pptx":
            if not (libs.get("python_pptx") or has_soffice):
                return "PPTX", "Presentation", "python-pptx engine is unavailable.", []
            try:
                if libs.get("python_pptx"):
                    from pptx import Presentation

                    Presentation(resolved_path)
            except Exception as exc:
                return "PPTX", "Presentation", f"PowerPoint file appears corrupted or unreadable ({exc}).", []
            targets = ["TXT"]
            if has_soffice or libs.get("pymupdf"):
                targets.extend(["PDF", "PNG"])
            return "PPTX", "Presentation", "", targets

        if ext == ".ppt":
            if not has_soffice:
                return (
                    "PPT",
                    "Presentation",
                    "Legacy .ppt conversion requires LibreOffice headless installed on this computer.",
                    [],
                )
            return "PPT", "Presentation", "", ["PDF", "PPTX"]

    return src_fmt, "Unsupported", f"Format '.{src_fmt.lower()}' is not supported for conversion.", []


TARGET_METADATA: Dict[str, Dict[str, Any]] = {
    "PNG": {"label": "PNG Image", "short_label": "PNG", "category": "Image"},
    "JPG": {"label": "JPG Image", "short_label": "JPG", "category": "Image"},
    "WEBP": {"label": "WEBP Image", "short_label": "WEBP", "category": "Image"},
    "GIF": {"label": "GIF Image", "short_label": "GIF", "category": "Image"},
    "BMP": {"label": "BMP Image", "short_label": "BMP", "category": "Image"},
    "PDF": {"label": "PDF Document", "short_label": "PDF", "category": "Document"},
    "DOCX": {"label": "Word (DOCX)", "short_label": "DOCX", "category": "Document"},
    "PPTX": {"label": "PowerPoint (PPTX)", "short_label": "PPTX", "category": "Presentation"},
    "TXT": {"label": "Plain Text (TXT)", "short_label": "TXT", "category": "Document"},
    "MD": {"label": "Markdown (MD)", "short_label": "MD", "category": "Document"},
    "HTML": {"label": "HTML Document", "short_label": "HTML", "category": "Markup"},
    "JSON": {"label": "JSON Data", "short_label": "JSON", "category": "Data"},
    "CSV": {"label": "CSV Table", "short_label": "CSV", "category": "Spreadsheet"},
    "XLSX": {"label": "Excel Workbook", "short_label": "XLSX", "category": "Spreadsheet"},
    "MERGE_PDF": {
        "label": "Merge into One PDF",
        "short_label": "Merge PDF",
        "category": "PDF Bundle",
        "is_merge": True,
    },
}


def inspect_files_for_conversion(
    file_paths: List[str],
    desktop_override: Optional[str] = None,
) -> InspectConversionResponse:
    default_dest = get_default_converted_dir(desktop_override=desktop_override)
    has_soffice = bool(_find_libreoffice_binary())
    inspected: List[InspectedConversionFile] = []
    seen_paths_lower: Set[str] = set()

    for raw in file_paths:
        raw_clean = (raw or "").strip()
        if not raw_clean:
            continue
        norm_key = os.path.normcase(os.path.abspath(raw_clean))
        if norm_key in seen_paths_lower:
            continue
        seen_paths_lower.add(norm_key)

        name = os.path.basename(raw_clean) or raw_clean
        ext = os.path.splitext(name)[1].lower()
        try:
            resolved = validate_conversion_source_file(raw_clean)
            size_bytes = os.stat(resolved, follow_symlinks=False).st_size
            src_fmt, category, content_err, targets = _categorize_and_validate_content(resolved)
            inspected.append(
                InspectedConversionFile(
                    original_path=resolved,
                    name=os.path.basename(resolved),
                    extension=ext,
                    source_format=src_fmt,
                    category=category,
                    size_bytes=size_bytes,
                    size_formatted=format_size(size_bytes),
                    valid=(not content_err and len(targets) > 0),
                    error_message=content_err or (None if targets else f"No conversion targets available for {src_fmt}."),
                    supported_targets=targets,
                )
            )
        except Exception as exc:
            inspected.append(
                InspectedConversionFile(
                    original_path=raw_clean,
                    name=name,
                    extension=ext,
                    source_format=(ext.lstrip(".").upper() or "FILE"),
                    category="Invalid",
                    size_bytes=0,
                    size_formatted="0 B",
                    valid=False,
                    error_message=str(exc),
                    supported_targets=[],
                )
            )

    valid_files = [f for f in inspected if f.valid]
    invalid_files = [f for f in inspected if not f.valid]

    compatible_targets: List[ConversionTargetOption] = []
    if valid_files:
        target_sets = [set(f.supported_targets) for f in valid_files]
        common = target_sets[0].intersection(*target_sets[1:])

        order = [
            "PNG", "JPG", "WEBP", "GIF", "BMP",
            "PDF", "DOCX", "PPTX",
            "TXT", "MD", "HTML", "JSON",
            "XLSX", "CSV",
        ]
        ordered_common = [t for t in order if t in common]

        categories_set = {f.category for f in valid_files}
        formats_set = {f.source_format for f in valid_files}

        # Enable Merge PDF cleanly when multiple images or PDFs are selected
        if len(valid_files) >= 2 and categories_set <= {"Image", "PDF"}:
            ordered_common.append("MERGE_PDF")

        for tgt in ordered_common:
            meta = TARGET_METADATA[tgt]
            limitation = None
            requires_opt = None
            mode_options: List[ConversionModeOption] = []
            if tgt == "DOCX" and "PDF" in formats_set:
                limitation = (
                    "Choose Editable Word Document (layout reconstruction) or Preserve Original Appearance (exact visual pages)."
                )
                mode_options = [
                    ConversionModeOption(
                        id="editable",
                        label="Editable Word Document",
                        description=(
                            "Reconstructs page size, margins, headings, paragraphs, bullet lists, tables, columns, and embedded images into native Word elements."
                        ),
                        limitation_note=(
                            "Complex graphic layouts or PDF fonts missing from Windows may undergo minor reflow or safe system font substitution."
                        ),
                        editable=True,
                        default=True,
                    ),
                    ConversionModeOption(
                        id="preserve_appearance",
                        label="Preserve Original Appearance",
                        description=(
                            "Preserves exact original PDF page dimensions, fonts, alignment, spacing, and visual styling inside Word page-by-page."
                        ),
                        limitation_note=(
                            "Pages are stored as high-resolution visual page frames inside Word; text cannot be edited as individual paragraphs."
                        ),
                        editable=False,
                        default=False,
                    ),
                ]
            elif tgt in ("PDF", "PPTX") and "PPT" in formats_set:
                requires_opt = "LibreOffice"
            elif tgt == "PDF" and "DOCX" in formats_set and not has_soffice:
                limitation = "Structured headings, text, and tables rendered cleanly; install LibreOffice for exact Word styling."
            elif tgt in ("PDF", "PNG") and "PPTX" in formats_set and not has_soffice:
                limitation = "Structured slide rendering (titles, bullets, tables, notes); install LibreOffice for exact theme graphics."
            elif tgt == "PDF" and bool(formats_set & {"XLSX", "XLSM"}) and not has_soffice:
                limitation = "Clean multi-column table PDF export; install LibreOffice for custom print areas."

            compatible_targets.append(
                ConversionTargetOption(
                    target_format=tgt,
                    label=meta["label"],
                    short_label=meta["short_label"],
                    category=meta["category"],
                    supported=True,
                    requires_optional=requires_opt,
                    limitation_note=limitation,
                    is_merge=bool(meta.get("is_merge", False)),
                    mode_options=mode_options,
                )
            )

        document_warnings: List[str] = []
        seen_warn: Set[str] = set()
        for vf in valid_files:
            if vf.source_format == "PDF":
                try:
                    prof = _inspect_pdf_document_profile(vf.original_path)
                    for w in prof.get("warnings", []):
                        if w not in seen_warn:
                            seen_warn.add(w)
                            document_warnings.append(w)
                except Exception:
                    pass

        source_category = (
            next(iter(categories_set)) if len(categories_set) == 1 else "Mixed Files"
        )
        source_format_label = (
            next(iter(formats_set)) if len(formats_set) == 1 else f"{len(formats_set)} Formats"
        )
    else:
        source_category = "No Valid Files"
        source_format_label = "—"
        document_warnings = []

    return InspectConversionResponse(
        files=inspected,
        compatible_targets=compatible_targets,
        valid_count=len(valid_files),
        invalid_count=len(invalid_files),
        source_category=source_category,
        source_format_label=source_format_label,
        default_destination=default_dest,
        document_warnings=document_warnings,
    )


# ---------------------------------------------------------------------------
# Individual Conversion Engines (Atomic Temp -> Validate -> Finalize)
# ---------------------------------------------------------------------------

def _convert_image_single(
    src_path: str,
    target_format: str,
    dest_dir: str,
    reserved: Set[str],
) -> str:
    from PIL import Image

    ext = os.path.splitext(src_path)[1].lower()
    stem = Path(src_path).stem
    ext_map = {
        "PNG": ".png",
        "JPG": ".jpg",
        "WEBP": ".webp",
        "GIF": ".gif",
        "BMP": ".bmp",
        "PDF": ".pdf",
    }
    target_ext = ext_map[target_format]
    temp_path = make_temp_output_path(dest_dir, target_ext)

    try:
        if ext in VECTOR_IMAGE_EXTS:
            import pymupdf as fitz

            svg_doc = fitz.open(src_path)
            try:
                if svg_doc.page_count < 1:
                    raise OSError("SVG produced 0 pages.")
                if target_format == "PDF":
                    pdf_bytes = svg_doc.convert_to_pdf()
                    pdf_doc = fitz.open("pdf", pdf_bytes)
                    try:
                        pdf_doc.save(temp_path, deflate=True)
                    finally:
                        pdf_doc.close()
                else:
                    page = svg_doc.load_page(0)
                    rect = page.rect
                    max_side = max(rect.width, rect.height, 1.0)
                    scale = min(3.0, max(1.0, 1600.0 / max_side))
                    if max_side * scale > 3200.0:
                        scale = 3200.0 / max_side
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=(target_format in ("PNG", "WEBP")))
                    mode = "RGBA" if pix.alpha else "RGB"
                    with Image.frombytes(mode, (pix.width, pix.height), pix.samples) as im:
                        if target_format == "JPG":
                            if im.mode == "RGBA":
                                bg = Image.new("RGB", im.size, (255, 255, 255))
                                bg.paste(im, mask=im.split()[3])
                                out_im = bg
                            else:
                                out_im = im.convert("RGB")
                            out_im.save(temp_path, format="JPEG", quality=92, optimize=True)
                        elif target_format == "PNG":
                            im.save(temp_path, format="PNG", optimize=True)
                        elif target_format == "WEBP":
                            im.save(temp_path, format="WEBP", quality=90)
                        else:
                            raise ValueError(f"Unsupported SVG target format: {target_format}")
            finally:
                svg_doc.close()
        else:
            with Image.open(src_path) as im:
                im.load()
                if target_format in ("JPG", "PDF", "BMP"):
                    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                        rgba = im.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[3])
                        out_im = bg
                    elif im.mode != "RGB":
                        out_im = im.convert("RGB")
                    else:
                        out_im = im

                    if target_format == "JPG":
                        out_im.save(temp_path, format="JPEG", quality=92, optimize=True)
                    elif target_format == "BMP":
                        out_im.save(temp_path, format="BMP")
                    else:
                        out_im.save(temp_path, format="PDF", resolution=150.0)
                elif target_format == "PNG":
                    out_im = im.convert("RGBA") if im.mode in ("P", "RGBA", "LA") else im.convert("RGB")
                    out_im.save(temp_path, format="PNG", optimize=True)
                elif target_format == "WEBP":
                    out_im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
                    out_im.save(temp_path, format="WEBP", quality=90)
                elif target_format == "GIF":
                    out_im = im.convert("P", palette=Image.Palette.ADAPTIVE)
                    out_im.save(temp_path, format="GIF")

        # Validate generated output before finalize
        if target_format == "PDF":
            import pymupdf as fitz

            d = fitz.open(temp_path)
            if d.page_count < 1:
                d.close()
                raise OSError("Generated PDF contained 0 pages.")
            d.close()
        else:
            with Image.open(temp_path) as check_im:
                check_im.verify()

        return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, target_ext, reserved)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _render_text_to_pdf(
    text: str,
    temp_path: str,
    *,
    page_w: int = 595,
    page_h: int = 842,
    font_size: float = 10.5,
) -> None:
    import pymupdf as fitz

    doc = fitz.open()
    try:
        margin = 44
        usable_w = page_w - margin * 2
        line_height = font_size * 1.4
        max_lines_per_page = max(1, int((page_h - margin * 2) // line_height))

        wrapped_lines: List[str] = []
        max_chars = max(40, int(usable_w // (font_size * 0.56)))
        for raw_line in (text or " ").splitlines() or [" "]:
            if len(raw_line) <= max_chars:
                wrapped_lines.append(raw_line)
            else:
                remaining = raw_line
                while len(remaining) > max_chars:
                    split_at = remaining.rfind(" ", 0, max_chars)
                    if split_at <= 0:
                        split_at = max_chars
                    wrapped_lines.append(remaining[:split_at].rstrip())
                    remaining = remaining[split_at:].lstrip()
                if remaining:
                    wrapped_lines.append(remaining)

        if not wrapped_lines:
            wrapped_lines = ["(Empty content)"]

        for start in range(0, len(wrapped_lines), max_lines_per_page):
            chunk = wrapped_lines[start : start + max_lines_per_page]
            page = doc.new_page(width=page_w, height=page_h)
            y = margin + font_size
            for line in chunk:
                page.insert_text((margin, y), line, fontname="helv", fontsize=font_size)
                y += line_height

        doc.save(temp_path, deflate=True)
    finally:
        doc.close()


def _wrap_text_lines(text: str, max_chars: int) -> List[str]:
    wrapped: List[str] = []
    for raw_line in (text or "").splitlines() or [""]:
        if len(raw_line) <= max_chars:
            wrapped.append(raw_line)
        else:
            rem = raw_line
            while len(rem) > max_chars:
                idx = rem.rfind(" ", 0, max_chars)
                if idx <= 0:
                    idx = max_chars
                wrapped.append(rem[:idx].rstrip())
                rem = rem[idx:].lstrip()
            if rem:
                wrapped.append(rem)
    return wrapped


def _render_docx_structured_to_pdf(src_path: str, temp_path: str) -> None:
    import docx
    import pymupdf as fitz

    word_doc = docx.Document(src_path)
    pdf = fitz.open()
    try:
        margin = 48
        page_w, page_h = 595, 842
        page = pdf.new_page(width=page_w, height=page_h)
        y = float(margin + 14)

        def _ensure_space(need_h: float) -> None:
            nonlocal page, y
            if y + need_h > page_h - margin:
                page = pdf.new_page(width=page_w, height=page_h)
                y = float(margin + 14)

        has_content = False
        for p in word_doc.paragraphs:
            txt = p.text.strip()
            if not txt:
                y += 6
                continue
            has_content = True
            style_name = (p.style.name or "").lower() if p.style else ""
            is_h1 = "heading 1" in style_name or style_name == "title"
            is_h2 = "heading 2" in style_name or "heading 3" in style_name
            fsize = 16.0 if is_h1 else (13.0 if is_h2 else 10.5)
            fontname = "hebo" if (is_h1 or is_h2) else "helv"
            max_chars = max(36, int((page_w - margin * 2) // (fsize * 0.56)))
            for line in _wrap_text_lines(txt, max_chars):
                _ensure_space(fsize * 1.5)
                page.insert_text((margin, y), line, fontname=fontname, fontsize=fsize)
                y += fsize * 1.45
            y += 4

        for tbl in word_doc.tables:
            for row in tbl.rows:
                row_txt = "  |  ".join(c.text.strip() for c in row.cells if c.text.strip())
                if not row_txt:
                    continue
                has_content = True
                for line in _wrap_text_lines(row_txt, 82):
                    _ensure_space(14.5)
                    page.insert_text((margin, y), line, fontname="helv", fontsize=9.5)
                    y += 13.5
            y += 8

        if not has_content:
            page.insert_text((margin, y), "(Empty Word document)", fontname="helv", fontsize=10.5)

        pdf.save(temp_path, deflate=True)
    finally:
        pdf.close()


def _render_pptx_slides_to_pdf(src_path: str, temp_path: str) -> None:
    import pymupdf as fitz
    from pptx import Presentation

    prs = Presentation(src_path)
    pdf = fitz.open()
    try:
        page_w, page_h = 960, 540  # Crisp 16:9 slide proportions
        margin = 48
        slides = list(prs.slides)
        if not slides:
            page = pdf.new_page(width=page_w, height=page_h)
            page.insert_text((margin, 100), "(Presentation contains no slides)", fontname="helv", fontsize=14)
        for s_idx, slide in enumerate(slides, start=1):
            page = pdf.new_page(width=page_w, height=page_h)
            # Subtle dark indigo header strip
            page.draw_rect(fitz.Rect(0, 0, page_w, 64), color=None, fill=(0.09, 0.11, 0.17))

            title_text = ""
            if slide.shapes.title and slide.shapes.title.text:
                title_text = slide.shapes.title.text.strip()
            header_label = title_text or f"Slide {s_idx}"
            page.insert_text((margin, 40), header_label[:85], fontname="hebo", fontsize=20, color=(1, 1, 1))
            page.insert_text(
                (page_w - 110, 40),
                f"{s_idx} / {len(slides)}",
                fontname="helv",
                fontsize=12,
                color=(0.75, 0.80, 0.90),
            )

            body_lines: List[str] = []
            for shape in slide.shapes:
                if slide.shapes.title and shape == slide.shapes.title:
                    continue
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        pt = para.text.strip()
                        if pt:
                            prefix = "• " if para.level == 0 else "   ◦ "
                            body_lines.append(f"{prefix}{pt}")
                elif shape.has_table:
                    for row in shape.table.rows:
                        row_txt = "  |  ".join(c.text.strip() for c in row.cells)
                        if row_txt.strip():
                            body_lines.append(f"[Table] {row_txt}")

            if slide.has_notes_slide:
                notes_tf = slide.notes_slide.notes_text_frame
                notes_txt = notes_tf.text.strip() if notes_tf else ""
                if notes_txt:
                    body_lines.append("")
                    body_lines.append(f"Notes: {notes_txt}")

            y = 104.0
            for raw_item in body_lines:
                for line in _wrap_text_lines(raw_item, 96):
                    if y > page_h - 42:
                        break
                    page.insert_text((margin, y), line, fontname="helv", fontsize=13, color=(0.12, 0.15, 0.22))
                    y += 20
                y += 4
                if y > page_h - 42:
                    break

            page.draw_line((margin, page_h - 28), (page_w - margin, page_h - 28), color=(0.86, 0.88, 0.92), width=0.8)
            page.insert_text(
                (margin, page_h - 14),
                os.path.basename(src_path),
                fontname="helv",
                fontsize=9,
                color=(0.45, 0.50, 0.58),
            )

        pdf.save(temp_path, deflate=True)
    finally:
        pdf.close()


_INSTALLED_FONTS_CACHE: Optional[Set[str]] = None

_SAFE_PDF_FONT_SUBSTITUTIONS: Dict[str, str] = {
    "helvetica": "Arial",
    "helvetica-bold": "Arial",
    "helvetica-oblique": "Arial",
    "helvetica-boldoblique": "Arial",
    "helv": "Arial",
    "hebo": "Arial",
    "heit": "Arial",
    "hebi": "Arial",
    "times-roman": "Times New Roman",
    "times-bold": "Times New Roman",
    "times-italic": "Times New Roman",
    "times-bolditalic": "Times New Roman",
    "times": "Times New Roman",
    "tiro": "Times New Roman",
    "tibo": "Times New Roman",
    "tiit": "Times New Roman",
    "tibi": "Times New Roman",
    "courier": "Courier New",
    "courier-bold": "Courier New",
    "courier-oblique": "Courier New",
    "courier-boldoblique": "Courier New",
    "cour": "Courier New",
    "cobo": "Courier New",
    "coit": "Courier New",
    "cobi": "Courier New",
    "symbol": "Segoe UI Symbol",
    "zapfdingbats": "Segoe UI Symbol",
}


def _get_installed_windows_fonts() -> Set[str]:
    global _INSTALLED_FONTS_CACHE
    if _INSTALLED_FONTS_CACHE is not None:
        return _INSTALLED_FONTS_CACHE

    fonts: Set[str] = set()
    if os.name == "nt":
        try:
            import winreg

            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as k:
                        idx = 0
                        while True:
                            try:
                                name, _, _ = winreg.EnumValue(k, idx)
                                clean = name.split("(")[0].strip().lower()
                                if clean:
                                    fonts.add(clean)
                                    # Register base family prefix for style variants (e.g., "Calibri Bold" -> "calibri")
                                    for sep in (" & ", ","):
                                        if sep in clean:
                                            for sub in clean.split(sep):
                                                s_clean = sub.strip()
                                                if s_clean:
                                                    fonts.add(s_clean)
                                    base_stripped = re.sub(
                                        r"\s+(?:bold|italic|regular|medium|light|semibold|extrabold|black|narrow|condensed)+$",
                                        "",
                                        clean,
                                        flags=re.IGNORECASE,
                                    ).strip()
                                    if base_stripped:
                                        fonts.add(base_stripped)
                                idx += 1
                            except OSError:
                                break
                except OSError:
                    pass
        except Exception:
            pass
    else:
        # macOS / Linux: fontconfig, else the font folders (see pdf_docx_quality).
        try:
            from .pdf_docx_quality import _font_dir_names, _fontconfig_names

            for name in (_fontconfig_names() or _font_dir_names()):
                clean = name.strip().lower()
                if clean:
                    fonts.add(clean)
                    fonts.add(re.sub(r"\s+(?:bold|italic|regular|medium|light|semibold|extrabold|black|narrow|condensed)+$", "", clean).strip())
        except Exception:
            pass
    _INSTALLED_FONTS_CACHE = fonts
    return fonts


def _clean_pdf_font_family(raw_font_name: str) -> str:
    cleaned = re.sub(r"^[A-Z]{6}\+", "", (raw_font_name or "").strip())
    # Strip PostScript style suffix (e.g. Roboto-Bold -> Roboto, Calibri-Regular -> Calibri)
    cleaned = re.sub(
        r"[-,](?:Regular|Bold|Italic|Oblique|BoldItalic|BoldOblique|Medium|Light|SemiBold|ExtraBold|Black|Book|Roman|PSMT|MT)+$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    # "ArialMT", "TimesNewRomanPSMT", "Arial-BoldMT": the Monotype suffix without a separator.
    cleaned = re.sub(r"(?<=[a-z])(?:PSMT|PS|MT)$", "", cleaned).strip()
    cleaned = re.sub(
        r"[-,](?:Regular|Bold|Italic|Oblique|BoldItalic|BoldOblique|Medium|Light|SemiBold|ExtraBold|Black|Book|Roman)+$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned


def _resolve_pdf_font_name(raw_font_name: str, installed_fonts: Set[str]) -> Tuple[str, Optional[str]]:
    raw_clean = re.sub(r"^[A-Z]{6}\+", "", (raw_font_name or "").strip())
    if not raw_clean:
        return "", None

    lower_raw = raw_clean.lower()
    if lower_raw in _SAFE_PDF_FONT_SUBSTITUTIONS:
        mapped = _SAFE_PDF_FONT_SUBSTITUTIONS[lower_raw]
        return mapped, (
            f"PDF font '{raw_clean}' was mapped to Windows metric-compatible '{mapped}'."
        )

    family = _clean_pdf_font_family(raw_clean)
    lower_fam = family.lower()
    if lower_fam in _SAFE_PDF_FONT_SUBSTITUTIONS:
        mapped = _SAFE_PDF_FONT_SUBSTITUTIONS[lower_fam]
        return mapped, (
            f"PDF font '{raw_clean}' was mapped to Windows metric-compatible '{mapped}'."
        )

    # Check if cleaned family or space-separated CamelCase variant (TimesNewRoman -> Times New Roman) is installed
    spaced_fam = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", family).strip()
    if lower_fam in installed_fonts:
        return family, None
    if spaced_fam.lower() in installed_fonts:
        return spaced_fam, None

    if installed_fonts:
        return family, (
            f"PDF font '{family}' is not installed on this computer and cannot be embedded in DOCX; Word may substitute an available system font."
        )
    return family, None


def _inspect_pdf_document_profile(src_path: str) -> Dict[str, Any]:
    import pymupdf as fitz

    installed_fonts = _get_installed_windows_fonts()
    has_ocr = bool(_find_tesseract_binary())
    doc = fitz.open(src_path)
    try:
        total_chars = 0
        total_images = 0
        scanned_pages: List[int] = []
        font_map: Dict[str, str] = {}
        warnings: List[str] = []
        seen_warn: Set[str] = set()

        def _add_warn(msg: Optional[str]) -> None:
            if msg and msg not in seen_warn:
                seen_warn.add(msg)
                warnings.append(msg)

        for p_idx in range(doc.page_count):
            page = doc.load_page(p_idx)
            txt_len = len(page.get_text("text").strip())
            imgs = len(page.get_images(full=False))
            total_chars += txt_len
            total_images += imgs
            if txt_len < 10 and imgs > 0:
                scanned_pages.append(p_idx + 1)

            for font_entry in page.get_fonts(full=True):
                raw_font = str(font_entry[3] or "").strip()
                if not raw_font:
                    continue
                resolved_font, warn = _resolve_pdf_font_name(raw_font, installed_fonts)
                if resolved_font:
                    font_map[raw_font] = resolved_font
                    stripped_subset = re.sub(r"^[A-Z]{6}\+", "", raw_font)
                    font_map[stripped_subset] = resolved_font
                if warn:
                    _add_warn(warn)

        is_fully_scanned = (doc.page_count > 0 and len(scanned_pages) == doc.page_count)
        if scanned_pages:
            sample = ", ".join(str(p) for p in scanned_pages[:5])
            suffix = "..." if len(scanned_pages) > 5 else ""
            if has_ocr:
                _add_warn(
                    f"Scanned page(s) {sample}{suffix} detected; Tesseract OCR will extract text where possible."
                )
            else:
                _add_warn(
                    f"Scanned (image-only) page(s) {sample}{suffix} detected and Tesseract OCR is unavailable; "
                    "non-OCR pages are preserved visually as sized page images, or select 'Preserve Original Appearance'."
                )

        return {
            "page_count": doc.page_count,
            "total_text_chars": total_chars,
            "total_images": total_images,
            "scanned_pages": scanned_pages,
            "is_fully_scanned": is_fully_scanned,
            "warnings": warnings,
            "font_map": font_map,
        }
    finally:
        doc.close()


def _normalize_docx_fonts_safely(docx_path: str, font_map: Dict[str, str]) -> List[str]:
    """
    Cleans PDF subset prefixes (ABCDEF+) and resolves PostScript font names inside generated DOCX
    XML (`w:rFonts`) to valid Windows font names when known/installed, reporting any remaining
    missing local fonts cleanly without redistributing copyrighted font files.
    """
    import zipfile
    import lxml.etree as LET

    installed_fonts = _get_installed_windows_fonts()
    extra_warnings: List[str] = []
    seen_warn: Set[str] = set()
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    rfonts_tag = f"{{{w_ns}}}rFonts"
    font_attrs = (
        f"{{{w_ns}}}ascii",
        f"{{{w_ns}}}hAnsi",
        f"{{{w_ns}}}cs",
        f"{{{w_ns}}}eastAsia",
    )

    tmp_zip = f"{docx_path}.fontnorm.tmp"
    changed_any = False
    try:
        with zipfile.ZipFile(docx_path, "r") as zin, zipfile.ZipFile(
            tmp_zip, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("word/") and item.filename.endswith(".xml"):
                    try:
                        root = LET.fromstring(data)
                        xml_changed = False
                        for el in root.iter(rfonts_tag):
                            for attr in font_attrs:
                                val = el.attrib.get(attr)
                                if not val:
                                    continue
                                if val in font_map:
                                    new_val = font_map[val]
                                    warn = None
                                else:
                                    new_val, warn = _resolve_pdf_font_name(val, installed_fonts)
                                if new_val and new_val != val:
                                    el.attrib[attr] = new_val
                                    xml_changed = True
                                if warn and warn not in seen_warn:
                                    seen_warn.add(warn)
                                    extra_warnings.append(warn)
                        if xml_changed:
                            data = LET.tostring(root, xml_declaration=True, encoding="UTF-8", standalone="yes")
                            changed_any = True
                    except Exception:
                        pass
                zout.writestr(item, data)

        if changed_any and os.path.isfile(tmp_zip):
            os.replace(tmp_zip, docx_path)
    finally:
        if os.path.exists(tmp_zip):
            try:
                os.remove(tmp_zip)
            except OSError:
                pass
    return extra_warnings


def _embed_pdf_pages_visually_into_docx(src_path: str, temp_docx_path: str) -> int:
    import docx
    from docx.shared import Inches, Pt
    from docx.enum.section import WD_SECTION_START
    import pymupdf as fitz

    pdf = fitz.open(src_path)
    word_doc = docx.Document()
    staging_dir = os.path.dirname(os.path.abspath(temp_docx_path))
    temp_imgs: List[str] = []
    try:
        for idx in range(pdf.page_count):
            page = pdf.load_page(idx)
            rect = page.rect
            w_in = max(1.0, float(rect.width) / 72.0)
            h_in = max(1.0, float(rect.height) / 72.0)

            if idx == 0:
                sec = word_doc.sections[0]
            else:
                sec = word_doc.add_section(WD_SECTION_START.NEW_PAGE)

            sec.page_width = Inches(w_in)
            sec.page_height = Inches(h_in)
            sec.top_margin = Inches(0)
            sec.bottom_margin = Inches(0)
            sec.left_margin = Inches(0)
            sec.right_margin = Inches(0)
            sec.header_distance = Inches(0)
            sec.footer_distance = Inches(0)

            max_dim = max(rect.width, rect.height, 1.0)
            zoom = 200.0 / 72.0
            if max_dim * zoom > 3600.0:
                zoom = 3600.0 / max_dim
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)

            img_tmp = os.path.join(staging_dir, f".taskpilot_pg_{uuid.uuid4().hex[:8]}.png")
            temp_imgs.append(img_tmp)
            pix.save(img_tmp)

            # Reuse first empty default paragraph on page 1; add single paragraph on subsequent sections
            para = word_doc.add_paragraph()
            para.paragraph_format.space_before = Pt(0)
            para.paragraph_format.space_after = Pt(0)
            para.paragraph_format.line_spacing = 1.0
            run = para.add_run()
            run.add_picture(img_tmp, width=Inches(max(0.5, w_in - 0.02)), height=Inches(max(0.5, h_in - 0.02)))

        word_doc.save(temp_docx_path)
        docx.Document(temp_docx_path)
        return pdf.page_count
    finally:
        pdf.close()
        for p in temp_imgs:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def _pdf_font_map(src_path: str) -> Dict[str, str]:
    """PDF font names (with and without subset prefix) -> the Word family the layout engine uses."""
    import pymupdf as fitz

    from .pdf_docx_layout import pdf_font_family

    font_map: Dict[str, str] = {}
    doc = fitz.open(src_path)
    try:
        for page in doc:
            for entry in page.get_fonts(full=True):
                raw = str(entry[3] or "").strip()
                if raw:
                    family = pdf_font_family(raw)[0]
                    if family:
                        font_map[raw] = family
                        font_map[re.sub(r"^[A-Z]{6}\+", "", raw)] = family
    finally:
        doc.close()
    return font_map


def _ocr_pdf_to_docx(src_path: str, temp_docx: str, dest_dir: str) -> None:
    """Scanned PDF with Tesseract available: OCR text layer, then pdf2docx. (Not exercised by
    the test suites on machines without Tesseract.)"""
    import pymupdf as fitz

    ocr_pdf_tmp = make_temp_output_path(dest_dir, ".pdf")
    try:
        doc = fitz.open(src_path)
        try:
            ocr_doc = fitz.open()
            try:
                for idx in range(doc.page_count):
                    pg = doc.load_page(idx)
                    tp = pg.get_textpage_ocr(language="eng", dpi=200, full=True)
                    new_pg = ocr_doc.new_page(width=pg.rect.width, height=pg.rect.height)
                    for block in tp.extractBLOCKS():
                        x0, y0, _, _, text_blk, _, _ = block
                        txt = (text_blk or "").strip()
                        if txt:
                            new_pg.insert_text((x0, max(12, y0 + 10)), txt, fontsize=10.5)
                ocr_doc.save(ocr_pdf_tmp)
            finally:
                ocr_doc.close()
        finally:
            doc.close()
        from .pdf_docx_layout import build_pdf2docx_docx

        build_pdf2docx_docx(ocr_pdf_tmp, temp_docx)
    finally:
        if os.path.exists(ocr_pdf_tmp):
            try:
                os.remove(ocr_pdf_tmp)
            except OSError:
                pass


def _build_editable_pdf_docx(src_path: str, temp_docx: str, dest_dir: str) -> Dict[str, Any]:
    """Writes the editable DOCX for `src_path` to `temp_docx`.

    The strategy comes from the PDF's structure (pdf_docx_layout.analyze_pdf/choose_strategy);
    every candidate output is graded against the PDF (pdf_docx_quality.assess_docx). When the
    first engine's grade is below "good" the other engine is tried and the better result kept.
    Returns {"warnings", "quality", "exact_layout"} where exact_layout asks for the
    image-based companion copy."""
    import docx
    import pymupdf as fitz

    from . import pdf_docx_quality as quality
    from .pdf_docx_layout import analyze_pdf, build_layout_docx, build_pdf2docx_docx, choose_strategy

    doc = fitz.open(src_path)
    try:
        analysis = analyze_pdf(doc)
    finally:
        doc.close()
    strategy, reasons = choose_strategy(analysis)
    summary = analysis.summary()
    warnings: List[str] = []
    has_ocr = bool(_find_tesseract_binary())

    if strategy == "scanned":
        if has_ocr:
            _ocr_pdf_to_docx(src_path, temp_docx, dest_dir)
            docx.Document(temp_docx)
            report = quality.assess_docx(src_path, temp_docx, engine="ocr", strategy=strategy, analysis=analysis)
            warnings.append("The PDF pages are scanned images; text was recognized with OCR and may contain recognition errors.")
        else:
            _embed_pdf_pages_visually_into_docx(src_path, temp_docx)
            report = quality.assess_docx(src_path, temp_docx, engine="page_images", strategy=strategy,
                                         analysis=analysis, image_based=True)
            warnings.append(
                "The PDF contains scanned page images and no text. OCR (Tesseract) is not installed, so the pages "
                "were placed in the document as images: the layout matches, but the text is not editable."
            )
        report["strategy_reasons"] = reasons
        return {"warnings": warnings, "quality": report, "exact_layout": False}

    engines = ["layout", "pdf2docx"] if strategy == "layout" else ["pdf2docx", "layout"]
    font_map: Optional[Dict[str, str]] = None
    candidates: List[Tuple[Dict[str, Any], str]] = []
    errors: List[str] = []
    try:
        for engine in engines:
            out = make_temp_output_path(dest_dir, ".docx")
            try:
                if engine == "layout":
                    info = build_layout_docx(src_path, out, analysis)
                    estimated = info.get("estimated_pages")
                else:
                    build_pdf2docx_docx(src_path, out)
                    if font_map is None:
                        font_map = _pdf_font_map(src_path)
                    _normalize_docx_fonts_safely(out, font_map)  # its notices are replaced by the font check
                    estimated = None
                docx.Document(out)
                report = quality.assess_docx(src_path, out, engine=engine, strategy=strategy,
                                             analysis=analysis, estimated_pages=estimated)
                candidates.append((report, out))
            except Exception as exc:  # noqa: BLE001 - one engine failing falls back to the other
                errors.append(f"{engine}: {exc.__class__.__name__}")
                if os.path.exists(out):
                    try:
                        os.remove(out)
                    except OSError:
                        pass
                continue
            if report.get("grade") in ("high", "good"):
                break
        if not candidates:
            raise RuntimeError("The PDF could not be converted to an editable Word document (" + ", ".join(errors) + ").")
        best_report, best_path = candidates[0]
        for report, path in candidates[1:]:
            if quality.better(report, best_report) is report and report is not best_report:
                best_report, best_path = report, path
        os.replace(best_path, temp_docx)
    finally:
        for _report, path in candidates:
            if path != temp_docx and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

    best_report["strategy_reasons"] = reasons
    best_report["engines_tried"] = [r.get("engine") for r, _p in candidates]
    grade = best_report.get("grade")
    warnings.append(f"Quality check: {best_report.get('label')}. {best_report.get('summary')}")
    for detail in best_report.get("warnings", []):
        warnings.append(f"Quality check: {detail}")
    for family in best_report.get("missing_fonts", []):
        warnings.append(
            f"Font '{family}' is used by the document but is not installed on this computer; "
            "Word will show a substitute font, so line breaks may differ."
        )
    if summary.get("scanned_pages"):
        pages = ", ".join(str(n) for n in summary["scanned_pages"][:5]) + ("..." if len(summary["scanned_pages"]) > 5 else "")
        warnings.append(
            f"Page(s) {pages} contain only scanned images; they were kept as pictures and their text is not editable"
            + ("." if has_ocr else " (OCR is not installed).")
        )
    if summary.get("ocr_layer_pages"):
        warnings.append("Text was taken from the PDF's existing OCR text layer, which may contain recognition errors.")
    if summary.get("graphics") and best_report.get("engine") == "layout":
        warnings.append("Vector drawings and images are placed as pictures; they are not editable shapes.")
    return {"warnings": warnings, "quality": best_report, "exact_layout": grade not in ("high", "good")}


def _image_based_quality(src_path: str) -> Dict[str, Any]:
    from .pdf_docx_quality import GRADE_LABELS

    import pymupdf as fitz

    doc = fitz.open(src_path)
    try:
        pages = doc.page_count
    finally:
        doc.close()
    return {"grade": "image_based", "label": GRADE_LABELS["image_based"], "score": None, "engine": "page_images",
            "strategy": "preserve_appearance", "pdf_pages": pages, "estimated_docx_pages": pages, "checks": {},
            "warnings": [], "summary": "Pages were placed as images: the layout looks like the PDF, but the text is not editable."}


def _convert_pdf_to_docx_with_mode(
    src_path: str,
    dest_dir: str,
    stem: str,
    reserved: Set[str],
    conversion_mode: str = "editable",
    report_out: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[str]]:
    """Returns (docx path, notices). `report_out`, when given, receives "quality" (the
    pdf_docx_quality report) and "extra_outputs" (companion files such as the exact-layout copy)."""
    mode = (conversion_mode or "editable").strip().lower()
    if mode not in ("editable", "preserve_appearance"):
        mode = "editable"

    temp_path = make_temp_output_path(dest_dir, ".docx")
    warnings: List[str] = []
    extra_outputs: List[Dict[str, str]] = []
    try:
        if mode == "preserve_appearance":
            _embed_pdf_pages_visually_into_docx(src_path, temp_path)
            warnings.append(
                "Preserve Original Appearance mode embedded high-resolution visual pages matching exact PDF dimensions. Individual text cannot be edited directly."
            )
            final_path = finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".docx", reserved)
            if report_out is not None:
                report_out["quality"] = _image_based_quality(src_path)
                report_out["extra_outputs"] = extra_outputs
            return final_path, warnings

        result = _build_editable_pdf_docx(src_path, temp_path, dest_dir)
        warnings.extend(result["warnings"])
        final_path = finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".docx", reserved)

        if result["exact_layout"]:
            exact_tmp = make_temp_output_path(dest_dir, ".docx")
            try:
                _embed_pdf_pages_visually_into_docx(src_path, exact_tmp)
                exact_path = finalize_temp_output_no_overwrite(exact_tmp, dest_dir, f"{stem} (exact layout)", ".docx", reserved)
                extra_outputs.append({"path": exact_path, "kind": "exact_layout",
                                      "label": "Exact layout copy (image-based, not editable)"})
                warnings.append(
                    f"The editable document may differ from the PDF, so an exact-layout copy was also saved as "
                    f"'{os.path.basename(exact_path)}'. That copy shows each page as an image: it looks like the PDF, "
                    "but its text cannot be edited."
                )
            except Exception as exc:  # noqa: BLE001 - the editable document is still delivered
                warnings.append(f"The exact-layout copy could not be created ({exc.__class__.__name__}).")
            finally:
                if os.path.exists(exact_tmp):
                    try:
                        os.remove(exact_tmp)
                    except OSError:
                        pass

        if report_out is not None:
            report_out["quality"] = result["quality"]
            report_out["extra_outputs"] = extra_outputs
        return final_path, warnings
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _convert_pdf_single(
    src_path: str,
    target_format: str,
    dest_dir: str,
    reserved: Set[str],
    conversion_mode: Optional[str] = None,
    warnings_out: Optional[List[str]] = None,
    outputs_out: Optional[List[str]] = None,
    report_out: Optional[Dict[str, Any]] = None,
) -> str:
    """Returns the (first) output path. A multi-page PDF converted to images produces one
    file per page; when `outputs_out` is given, every finished file is appended to it.
    PDF -> DOCX fills `report_out` with the quality report and companion outputs."""
    import pymupdf as fitz

    stem = Path(src_path).stem
    doc = fitz.open(src_path)
    try:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("Password-protected PDFs cannot be converted.")

        if target_format == "TXT":
            temp_path = make_temp_output_path(dest_dir, ".txt")
            try:
                pages_txt = []
                for idx in range(doc.page_count):
                    txt = doc.load_page(idx).get_text("text").strip()
                    pages_txt.append(f"--- Page {idx + 1} ---\n{txt}")
                content = "\n\n".join(pages_txt).strip() or "(No extractable text found in PDF; pages may be scanned images.)"
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "DOCX":
            if not doc.is_closed:
                doc.close()
            report: Dict[str, Any] = {}
            final_docx, conv_warnings = _convert_pdf_to_docx_with_mode(
                src_path=src_path,
                dest_dir=dest_dir,
                stem=stem,
                reserved=reserved,
                conversion_mode=conversion_mode or "editable",
                report_out=report,
            )
            if warnings_out is not None and conv_warnings:
                warnings_out.extend(conv_warnings)
            if outputs_out is not None:
                outputs_out.append(final_docx)
                outputs_out.extend(e["path"] for e in report.get("extra_outputs", []))
            if report_out is not None:
                report_out.update(report)
            return final_docx

        if target_format in ("PNG", "JPG", "WEBP"):
            ext_map = {"PNG": ".png", "JPG": ".jpg", "WEBP": ".webp"}
            ext = ext_map[target_format]
            first_final = None
            from PIL import Image

            for idx in range(doc.page_count):
                pix = doc.load_page(idx).get_pixmap(dpi=150, alpha=False)
                temp_path = make_temp_output_path(dest_dir, ext)
                try:
                    if target_format == "PNG":
                        pix.save(temp_path)
                    else:
                        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        if target_format == "JPG":
                            img.save(temp_path, format="JPEG", quality=92, optimize=True)
                        else:
                            img.save(temp_path, format="WEBP", quality=90)
                    page_stem = stem if doc.page_count == 1 else f"{stem}_page_{idx + 1}"
                    final_page_path = finalize_temp_output_no_overwrite(
                        temp_path, dest_dir, page_stem, ext, reserved
                    )
                    if outputs_out is not None:
                        outputs_out.append(final_page_path)
                    if first_final is None:
                        first_final = final_page_path
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
            if not first_final:
                raise OSError("No pages were rendered from PDF.")
            return first_final

        raise ValueError(f"Unsupported PDF target format: {target_format}")
    finally:
        if not doc.is_closed:
            doc.close()


def _soffice_command(soffice: str, *args: str) -> List[str]:
    """LibreOffice command line. The cloud conversion sandbox sets TASKPILOT_LO_PROFILE_DIR
    so every job runs with its own throw-away profile (macros disabled there); without it
    (desktop) the command is unchanged."""
    profile = (os.environ.get("TASKPILOT_LO_PROFILE_DIR") or "").strip()
    extra = [f"-env:UserInstallation={Path(profile).resolve().as_uri()}"] if profile else []
    return [soffice, *extra, *args]


_SOFFICE_DEFAULT_TIMEOUT = 120


def _soffice_timeout() -> int:
    """Seconds one LibreOffice run may take. Desktop: 120. Inside the cloud sandbox the
    job already has its own (configurable) time limit, so LibreOffice may use all of it:
    on a slow shared CPU a large spreadsheet can need more than 120 s."""
    try:
        sandbox = int((os.environ.get("TASKPILOT_SANDBOX_CPU_SECONDS") or "0").strip())
    except ValueError:
        sandbox = 0
    return max(_SOFFICE_DEFAULT_TIMEOUT, sandbox)


def _convert_libreoffice_to(
    src_path: str,
    target_ext_no_dot: str,
    dest_dir: str,
    reserved: Set[str],
) -> str:
    soffice = _find_libreoffice_binary()
    if not soffice:
        raise RuntimeError("LibreOffice headless (soffice) is required for this conversion and is not installed.")

    stem = Path(src_path).stem
    fmt_clean = target_ext_no_dot.lower().lstrip(".")
    staging_dir = os.path.join(dest_dir, f".taskpilot_lo_tmp_{uuid.uuid4().hex[:8]}")
    os.makedirs(staging_dir, exist_ok=True)
    try:
        proc = subprocess.run(
            _soffice_command(soffice, "--headless", "--norestore", "--convert-to", fmt_clean, "--outdir", staging_dir, src_path),
            capture_output=True,
            text=True,
            timeout=_soffice_timeout(),
            check=False,
        )
        produced = os.path.join(staging_dir, f"{stem}.{fmt_clean}")
        if proc.returncode != 0 or not os.path.isfile(produced):
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "LibreOffice conversion failed.")
        return finalize_temp_output_no_overwrite(produced, dest_dir, stem, f".{fmt_clean}", reserved)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def _convert_libreoffice_to_pdf(
    src_path: str,
    dest_dir: str,
    reserved: Set[str],
) -> str:
    return _convert_libreoffice_to(src_path, "pdf", dest_dir, reserved)


def _convert_single_item(
    src_path: str,
    src_fmt: str,
    target_format: str,
    dest_dir: str,
    reserved: Set[str],
    outputs_out: Optional[List[str]] = None,
) -> str:
    """Returns the (first) output path. PDF -> images and PPTX -> PNG produce one file per
    page/slide; when `outputs_out` is given, those files are appended to it (single-file
    conversions leave it untouched: the returned path is the only output)."""
    ext = os.path.splitext(src_path)[1].lower()
    stem = Path(src_path).stem
    has_soffice = bool(_find_libreoffice_binary())

    if ext in IMAGE_EXTS:
        return _convert_image_single(src_path, target_format, dest_dir, reserved)

    if ext in PDF_EXTS:
        return _convert_pdf_single(src_path, target_format, dest_dir, reserved, outputs_out=outputs_out)

    if ext in WORD_EXTS:
        import docx

        word_doc = docx.Document(src_path)
        if target_format == "TXT":
            temp_path = make_temp_output_path(dest_dir, ".txt")
            try:
                lines = [p.text for p in word_doc.paragraphs if p.text.strip()]
                for tbl in word_doc.tables:
                    for row in tbl.rows:
                        row_txt = "\t".join(c.text.strip() for c in row.cells)
                        if row_txt.strip():
                            lines.append(row_txt)
                text_out = "\n".join(lines).strip() or "(Empty document)"
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text_out + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "MD":
            temp_path = make_temp_output_path(dest_dir, ".md")
            try:
                md_lines: List[str] = []
                for p in word_doc.paragraphs:
                    txt = p.text.strip()
                    if not txt:
                        md_lines.append("")
                        continue
                    sname = (p.style.name or "").lower() if p.style else ""
                    m = re.search(r"heading\s+(\d)", sname)
                    if m:
                        lvl = min(6, max(1, int(m.group(1))))
                        md_lines.append(f"{'#' * lvl} {txt}")
                    elif "title" in sname:
                        md_lines.append(f"# {txt}")
                    elif "list" in sname:
                        md_lines.append(f"- {txt}")
                    else:
                        md_lines.append(txt)
                for tbl in word_doc.tables:
                    md_lines.append("")
                    for r_idx, row in enumerate(tbl.rows):
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                        md_lines.append("| " + " | ".join(cells) + " |")
                        if r_idx == 0:
                            md_lines.append("| " + " | ".join("---" for _ in cells) + " |")
                out_md = re.sub(r"\n{3,}", "\n\n", "\n".join(md_lines)).strip() or "(Empty document)"
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(out_md + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".md", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "HTML":
            temp_path = make_temp_output_path(dest_dir, ".html")
            try:
                html_parts: List[str] = []
                for p in word_doc.paragraphs:
                    txt = p.text.strip()
                    if not txt:
                        continue
                    sname = (p.style.name or "").lower() if p.style else ""
                    m = re.search(r"heading\s+(\d)", sname)
                    if m:
                        lvl = min(6, max(1, int(m.group(1))))
                        html_parts.append(f"<h{lvl}>{html.escape(txt)}</h{lvl}>")
                    elif "title" in sname:
                        html_parts.append(f"<h1>{html.escape(txt)}</h1>")
                    else:
                        html_parts.append(f"<p>{html.escape(txt)}</p>")
                for tbl in word_doc.tables:
                    html_parts.append("<table><tbody>")
                    for r_idx, row in enumerate(tbl.rows):
                        tag = "th" if r_idx == 0 else "td"
                        html_parts.append(
                            "<tr>" + "".join(f"<{tag}>{html.escape(c.text.strip())}</{tag}>" for c in row.cells) + "</tr>"
                        )
                    html_parts.append("</tbody></table>")
                doc_html = _wrap_clean_html_document(stem, "\n".join(html_parts) or "<p>(Empty document)</p>")
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(doc_html)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".html", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "PDF":
            if has_soffice:
                return _convert_libreoffice_to_pdf(src_path, dest_dir, reserved)
            temp_path = make_temp_output_path(dest_dir, ".pdf")
            try:
                _render_docx_structured_to_pdf(src_path, temp_path)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".pdf", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

    if ext == ".ppt":
        if target_format == "PDF":
            return _convert_libreoffice_to_pdf(src_path, dest_dir, reserved)
        if target_format == "PPTX":
            return _convert_libreoffice_to(src_path, "pptx", dest_dir, reserved)

    if ext == ".pptx":
        if target_format == "TXT":
            from pptx import Presentation

            temp_path = make_temp_output_path(dest_dir, ".txt")
            try:
                prs = Presentation(src_path)
                out_chunks: List[str] = []
                for idx, slide in enumerate(prs.slides, start=1):
                    lines = [f"--- Slide {idx} ---"]
                    if slide.shapes.title and slide.shapes.title.text.strip():
                        lines.append(f"Title: {slide.shapes.title.text.strip()}")
                    for shape in slide.shapes:
                        if slide.shapes.title and shape == slide.shapes.title:
                            continue
                        if shape.has_text_frame:
                            for para in shape.text_frame.paragraphs:
                                pt = para.text.strip()
                                if pt:
                                    lines.append(pt)
                        elif shape.has_table:
                            for row in shape.table.rows:
                                rt = " | ".join(c.text.strip() for c in row.cells)
                                if rt.strip():
                                    lines.append(rt)
                    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                        nt = slide.notes_slide.notes_text_frame.text.strip()
                        if nt:
                            lines.append(f"Notes: {nt}")
                    out_chunks.append("\n".join(lines))
                content = "\n\n".join(out_chunks).strip() or "(Empty presentation)"
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "PDF":
            if has_soffice:
                return _convert_libreoffice_to_pdf(src_path, dest_dir, reserved)
            temp_path = make_temp_output_path(dest_dir, ".pdf")
            try:
                _render_pptx_slides_to_pdf(src_path, temp_path)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".pdf", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "PNG":
            import pymupdf as fitz

            tmp_pdf = make_temp_output_path(dest_dir, ".pdf")
            try:
                if has_soffice:
                    soffice = _find_libreoffice_binary()
                    staging_dir = os.path.join(dest_dir, f".taskpilot_lo_tmp_{uuid.uuid4().hex[:8]}")
                    os.makedirs(staging_dir, exist_ok=True)
                    try:
                        proc = subprocess.run(
                            _soffice_command(soffice, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", staging_dir, src_path),
                            capture_output=True,
                            text=True,
                            timeout=_soffice_timeout(),
                            check=False,
                        )
                        produced = os.path.join(staging_dir, f"{stem}.pdf")
                        if proc.returncode == 0 and os.path.isfile(produced):
                            shutil.copyfile(produced, tmp_pdf)
                        else:
                            _render_pptx_slides_to_pdf(src_path, tmp_pdf)
                    finally:
                        shutil.rmtree(staging_dir, ignore_errors=True)
                else:
                    _render_pptx_slides_to_pdf(src_path, tmp_pdf)

                pdf_doc = fitz.open(tmp_pdf)
                first_png = None
                try:
                    for s_idx in range(pdf_doc.page_count):
                        pix = pdf_doc.load_page(s_idx).get_pixmap(dpi=150, alpha=False)
                        tmp_png = make_temp_output_path(dest_dir, ".png")
                        try:
                            pix.save(tmp_png)
                            slide_stem = stem if pdf_doc.page_count == 1 else f"{stem}_slide_{s_idx + 1}"
                            final_png = finalize_temp_output_no_overwrite(
                                tmp_png, dest_dir, slide_stem, ".png", reserved
                            )
                            if outputs_out is not None:
                                outputs_out.append(final_png)
                            if first_png is None:
                                first_png = final_png
                        finally:
                            if os.path.exists(tmp_png):
                                try:
                                    os.remove(tmp_png)
                                except OSError:
                                    pass
                finally:
                    pdf_doc.close()
                if not first_png:
                    raise OSError("No slides were rendered to PNG.")
                return first_png
            finally:
                if os.path.exists(tmp_pdf):
                    try:
                        os.remove(tmp_pdf)
                    except OSError:
                        pass

    if ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(src_path, read_only=True, data_only=True)
        try:
            if target_format == "CSV":
                temp_path = make_temp_output_path(dest_dir, ".csv")
                try:
                    ws = wb.active
                    with open(temp_path, "w", encoding="utf-8", newline="") as f:
                        writer = csv.writer(f)
                        for row in ws.iter_rows(values_only=True):
                            writer.writerow(["" if v is None else v for v in row])
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".csv", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            if target_format == "TXT":
                temp_path = make_temp_output_path(dest_dir, ".txt")
                try:
                    sections: List[str] = []
                    for sheet in wb.worksheets:
                        lines = [f"=== Sheet: {sheet.title} ==="]
                        for row in sheet.iter_rows(values_only=True):
                            vals = ["" if v is None else str(v) for v in row]
                            if any(v.strip() for v in vals):
                                lines.append("  |  ".join(vals))
                        sections.append("\n".join(lines))
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(("\n\n".join(sections).strip() or "(Empty workbook)") + "\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            if target_format == "JSON":
                temp_path = make_temp_output_path(dest_dir, ".json")
                try:
                    sheets_payload: Dict[str, Any] = {}
                    for sheet in wb.worksheets:
                        rows = [
                            ["" if v is None else (v.isoformat() if hasattr(v, "isoformat") else v) for v in r]
                            for r in sheet.iter_rows(values_only=True)
                            if any(v is not None and str(v).strip() != "" for v in r)
                        ]
                        if len(rows) >= 2 and all(isinstance(h, str) and h.strip() for h in rows[0]):
                            headers = [str(h).strip() or f"col_{i+1}" for i, h in enumerate(rows[0])]
                            records = [
                                {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
                                for r in rows[1:]
                            ]
                            sheets_payload[sheet.title] = records
                        else:
                            sheets_payload[sheet.title] = rows
                    final_obj = next(iter(sheets_payload.values())) if len(sheets_payload) == 1 else sheets_payload
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        json.dump(final_obj, f, indent=2, ensure_ascii=False, default=str)
                        f.write("\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".json", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            if target_format == "HTML":
                temp_path = make_temp_output_path(dest_dir, ".html")
                try:
                    ws = wb.active
                    rows = [["" if v is None else v for v in r] for r in ws.iter_rows(values_only=True)]
                    headers = [str(c) for c in rows[0]] if rows else []
                    body_rows = rows[1:] if len(rows) > 1 else []
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(_table_rows_to_html(headers, body_rows, stem))
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".html", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            if target_format == "PDF":
                if has_soffice:
                    wb.close()
                    return _convert_libreoffice_to_pdf(src_path, dest_dir, reserved)
                temp_path = make_temp_output_path(dest_dir, ".pdf")
                try:
                    lines: List[str] = []
                    for sheet in wb.worksheets:
                        lines.append(f"=== Sheet: {sheet.title} ===")
                        for row in sheet.iter_rows(values_only=True):
                            vals = ["" if v is None else str(v) for v in row]
                            if any(v.strip() for v in vals):
                                lines.append("  |  ".join(vals))
                        lines.append("")
                    _render_text_to_pdf("\n".join(lines), temp_path, page_w=842, page_h=595, font_size=9.5)
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".pdf", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
        finally:
            try:
                wb.close()
            except Exception:
                pass

    if ext == ".csv":
        raw_text = _read_text_with_fallback(src_path)
        parsed_rows = list(csv.reader(raw_text.splitlines()))
        if target_format == "XLSX":
            import openpyxl

            temp_path = make_temp_output_path(dest_dir, ".xlsx")
            try:
                wb = openpyxl.Workbook(write_only=True)
                ws = wb.create_sheet(title="Sheet1")
                for row in parsed_rows:
                    ws.append(row)
                wb.save(temp_path)
                wb.close()
                check = openpyxl.load_workbook(temp_path, read_only=True)
                check.close()
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".xlsx", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "PDF":
            temp_path = make_temp_output_path(dest_dir, ".pdf")
            try:
                lines = ["  |  ".join(row) for row in parsed_rows]
                _render_text_to_pdf("\n".join(lines) or "(Empty CSV)", temp_path, page_w=842, page_h=595, font_size=9.5)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".pdf", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "TXT":
            temp_path = make_temp_output_path(dest_dir, ".txt")
            try:
                lines = ["  |  ".join(row) for row in parsed_rows]
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(("\n".join(lines).strip() or "(Empty CSV)") + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "JSON":
            temp_path = make_temp_output_path(dest_dir, ".json")
            try:
                non_empty = [r for r in parsed_rows if any(str(c).strip() for c in r)]
                if len(non_empty) >= 2:
                    raw_headers = [c.strip() or f"col_{i+1}" for i, c in enumerate(non_empty[0])]
                    records = [
                        {raw_headers[i]: (r[i] if i < len(r) else "") for i in range(len(raw_headers))}
                        for r in non_empty[1:]
                    ]
                    payload: Any = records
                else:
                    payload = non_empty
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(payload, f, indent=2, ensure_ascii=False)
                    f.write("\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".json", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "HTML":
            temp_path = make_temp_output_path(dest_dir, ".html")
            try:
                headers = parsed_rows[0] if parsed_rows else []
                body_rows = parsed_rows[1:] if len(parsed_rows) > 1 else []
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(_table_rows_to_html(headers, body_rows, stem))
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".html", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

    if ext in TEXT_EXTS:
        raw_text = _read_text_with_fallback(src_path)
        if target_format == "TXT":
            temp_path = make_temp_output_path(dest_dir, ".txt")
            try:
                out_txt = _markdown_to_plain_text(raw_text) if ext == ".md" else raw_text
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write((out_txt or "(Empty document)").rstrip("\n") + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "MD":
            temp_path = make_temp_output_path(dest_dir, ".md")
            try:
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write((raw_text or "").rstrip("\n") + "\n")
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".md", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "HTML":
            temp_path = make_temp_output_path(dest_dir, ".html")
            try:
                doc_html = _markdown_to_html(raw_text, stem)
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(doc_html)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".html", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "CSV" and ext == ".txt":
            delim = _detect_tabular_text_delimiter(raw_text)
            if not delim:
                raise ValueError("Text file does not contain consistent delimited tabular rows for CSV conversion.")
            temp_path = make_temp_output_path(dest_dir, ".csv")
            try:
                with open(temp_path, "w", encoding="utf-8", newline="") as f:
                    writer = csv.writer(f)
                    for ln in raw_text.splitlines():
                        if ln.strip():
                            row = next(csv.reader([ln], delimiter=delim), [])
                            writer.writerow(row)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".csv", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "PDF":
            temp_path = make_temp_output_path(dest_dir, ".pdf")
            try:
                pdf_text = _markdown_to_plain_text(raw_text) if ext == ".md" else raw_text
                _render_text_to_pdf(pdf_text, temp_path)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".pdf", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        if target_format == "DOCX":
            import docx

            temp_path = make_temp_output_path(dest_dir, ".docx")
            try:
                word_doc = docx.Document()
                for line in raw_text.splitlines():
                    if ext == ".md":
                        m = re.match(r"^(#{1,4})\s+(.*)$", line.strip())
                        if m:
                            word_doc.add_heading(m.group(2), level=min(4, len(m.group(1))))
                            continue
                    word_doc.add_paragraph(line)
                word_doc.save(temp_path)
                docx.Document(temp_path)
                return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".docx", reserved)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

    if ext in MARKUP_EXTS:
        raw_text = _read_text_with_fallback(src_path)
        if ext in (".html", ".htm"):
            txt_out, md_out = _html_to_text_and_md(raw_text)
            if target_format == "TXT":
                temp_path = make_temp_output_path(dest_dir, ".txt")
                try:
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(txt_out + "\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
            if target_format == "MD":
                temp_path = make_temp_output_path(dest_dir, ".md")
                try:
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(md_out + "\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".md", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

        if ext == ".json":
            parsed = json.loads(raw_text)
            if target_format == "TXT":
                temp_path = make_temp_output_path(dest_dir, ".txt")
                try:
                    formatted = json.dumps(parsed, indent=2, ensure_ascii=False)
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(formatted + "\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            if target_format in ("CSV", "XLSX"):
                if not _is_tabular_json(parsed):
                    raise ValueError("JSON structure is not tabular and cannot be exported cleanly as CSV/XLSX.")
                rows_to_write: List[List[Any]] = []
                if isinstance(parsed[0], dict):
                    ordered_keys: List[str] = []
                    seen_k: Set[str] = set()
                    for obj in parsed:
                        for k in obj.keys():
                            ks = str(k)
                            if ks not in seen_k:
                                seen_k.add(ks)
                                ordered_keys.append(ks)
                    rows_to_write.append(ordered_keys)
                    for obj in parsed:
                        row_vals = []
                        for k in ordered_keys:
                            v = obj.get(k, "")
                            if isinstance(v, (dict, list)):
                                row_vals.append(json.dumps(v, ensure_ascii=False))
                            elif v is None:
                                row_vals.append("")
                            else:
                                row_vals.append(v)
                        rows_to_write.append(row_vals)
                else:
                    rows_to_write = [[("" if c is None else c) for c in row] for row in parsed]

                if target_format == "CSV":
                    temp_path = make_temp_output_path(dest_dir, ".csv")
                    try:
                        with open(temp_path, "w", encoding="utf-8", newline="") as f:
                            writer = csv.writer(f)
                            writer.writerows(rows_to_write)
                        return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".csv", reserved)
                    finally:
                        if os.path.exists(temp_path):
                            try:
                                os.remove(temp_path)
                            except OSError:
                                pass
                else:
                    import openpyxl

                    temp_path = make_temp_output_path(dest_dir, ".xlsx")
                    try:
                        wb = openpyxl.Workbook(write_only=True)
                        ws = wb.create_sheet(title="JSON Data")
                        for row in rows_to_write:
                            ws.append(row)
                        wb.save(temp_path)
                        wb.close()
                        check = openpyxl.load_workbook(temp_path, read_only=True)
                        check.close()
                        return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".xlsx", reserved)
                    finally:
                        if os.path.exists(temp_path):
                            try:
                                os.remove(temp_path)
                            except OSError:
                                pass

        if ext == ".xml":
            root = _safe_parse_xml(raw_text)
            root_tag = root.tag.split("}", 1)[-1]
            xml_obj = {root_tag: _xml_element_to_dict(root)}
            if target_format == "JSON":
                temp_path = make_temp_output_path(dest_dir, ".json")
                try:
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        json.dump(xml_obj, f, indent=2, ensure_ascii=False)
                        f.write("\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".json", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
            if target_format == "TXT":
                temp_path = make_temp_output_path(dest_dir, ".txt")
                try:
                    lines: List[str] = []

                    def _walk_xml(el: ET.Element, depth: int = 0) -> None:
                        tag = el.tag.split("}", 1)[-1]
                        attrs = " ".join(f'{k}="{v}"' for k, v in el.attrib.items())
                        indent = "  " * depth
                        text_v = (el.text or "").strip()
                        header = f"{indent}{tag}" + (f" [{attrs}]" if attrs else "")
                        if text_v and not list(el):
                            lines.append(f"{header}: {text_v}")
                        else:
                            lines.append(f"{header}:" if not text_v else f"{header}: {text_v}")
                            for ch in list(el):
                                _walk_xml(ch, depth + 1)

                    _walk_xml(root)
                    with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(("\n".join(lines).strip() or "(Empty XML)") + "\n")
                    return finalize_temp_output_no_overwrite(temp_path, dest_dir, stem, ".txt", reserved)
                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

    raise ValueError(f"Conversion {src_fmt} -> {target_format} is not supported.")


def _convert_merge_pdf(
    src_paths: List[str],
    dest_dir: str,
    reserved: Set[str],
    progress_cb: Optional[Callable[[int], None]] = None,
) -> str:
    import pymupdf as fitz

    temp_path = make_temp_output_path(dest_dir, ".pdf")
    merged_doc = fitz.open()
    first_stem = Path(src_paths[0]).stem if src_paths else "merged"
    desired_stem = f"{first_stem}_merged"

    try:
        for idx, p in enumerate(src_paths):
            ext = os.path.splitext(p)[1].lower()
            if ext in PDF_EXTS:
                sub = fitz.open(p)
                try:
                    if sub.needs_pass or sub.is_encrypted:
                        raise ValueError(f"'{os.path.basename(p)}' is password-protected.")
                    merged_doc.insert_pdf(sub)
                finally:
                    sub.close()
            elif ext in VECTOR_IMAGE_EXTS:
                svg_sub = fitz.open(p)
                try:
                    pdf_bytes = svg_sub.convert_to_pdf()
                    pdf_sub = fitz.open("pdf", pdf_bytes)
                    try:
                        merged_doc.insert_pdf(pdf_sub)
                    finally:
                        pdf_sub.close()
                finally:
                    svg_sub.close()
            elif ext in RASTER_IMAGE_EXTS:
                from PIL import Image

                img_pdf_tmp = make_temp_output_path(dest_dir, ".pdf")
                try:
                    with Image.open(p) as im:
                        im.load()
                        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                            rgba = im.convert("RGBA")
                            bg = Image.new("RGB", rgba.size, (255, 255, 255))
                            bg.paste(rgba, mask=rgba.split()[3])
                            out_im = bg
                        elif im.mode != "RGB":
                            out_im = im.convert("RGB")
                        else:
                            out_im = im
                        out_im.save(img_pdf_tmp, format="PDF", resolution=150.0)
                    img_sub = fitz.open(img_pdf_tmp)
                    try:
                        merged_doc.insert_pdf(img_sub)
                    finally:
                        img_sub.close()
                finally:
                    if os.path.exists(img_pdf_tmp):
                        try:
                            os.remove(img_pdf_tmp)
                        except OSError:
                            pass
            else:
                raise ValueError(f"File '{os.path.basename(p)}' cannot be merged into PDF.")

            if progress_cb:
                progress_cb(idx + 1)

        if merged_doc.page_count < 1:
            raise OSError("Merged PDF produced zero pages.")
        merged_doc.save(temp_path, deflate=True)
        merged_doc.close()

        check = fitz.open(temp_path)
        check.close()

        return finalize_temp_output_no_overwrite(temp_path, dest_dir, desired_stem, ".pdf", reserved)
    finally:
        try:
            merged_doc.close()
        except Exception:
            pass
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Background Job Execution & Lifecycle
# ---------------------------------------------------------------------------

def _job_dict_to_response(job: Dict[str, Any]) -> ConversionJobStatusResponse:
    items = [ConversionItemStatus(**it) for it in job["items"]]
    current_item = next((it for it in items if it.status == "PROCESSING"), None)
    return ConversionJobStatusResponse(
        job_id=job["job_id"],
        status=job["status"],
        target_format=job["target_format"],
        conversion_mode=job.get("conversion_mode"),
        destination_dir=job["destination_dir"],
        total_files=job["total_files"],
        completed_count=job["completed_count"],
        failed_count=job["failed_count"],
        cancelled_count=job["cancelled_count"],
        progress_pct=job["progress_pct"],
        current_filename=current_item.original_name if current_item else None,
        current_source_format=current_item.source_format if current_item else None,
        current_target_format=current_item.target_format if current_item else None,
        phase_label=job["phase_label"],
        created_at=job["created_at"],
        updated_at=job["updated_at"],
        items=items,
        warnings=list(job.get("warnings", [])),
        error_message=job.get("error_message"),
    )


def start_conversion_job(
    *,
    file_paths: List[str],
    target_format: str,
    destination_dir: Optional[str] = None,
    conversion_mode: Optional[str] = None,
    desktop_override: Optional[str] = None,
    db_path: Optional[str] = None,
) -> ConversionJobStatusResponse:
    norm_target = (target_format or "").strip().upper()
    if norm_target not in TARGET_METADATA:
        raise ValueError(f"Unsupported conversion target '{target_format}'.")

    norm_mode = (conversion_mode or "").strip().lower() or None
    if norm_mode and norm_mode not in ("editable", "preserve_appearance"):
        raise ValueError(f"Unsupported conversion mode '{conversion_mode}'.")

    dest_dir = validate_conversion_destination_dir(destination_dir, desktop_override=desktop_override)
    inspection = inspect_files_for_conversion(file_paths, desktop_override=desktop_override)

    valid_files = [f for f in inspection.files if f.valid]
    if not valid_files:
        first_err = next((f.error_message for f in inspection.files if f.error_message), "No valid files selected.")
        raise ValueError(first_err)

    compatible_keys = {opt.target_format for opt in inspection.compatible_targets}
    if norm_target not in compatible_keys:
        raise ValueError(
            f"Target format '{norm_target}' is not compatible with all selected files."
        )

    # Create destination directory ONLY when conversion actually starts
    os.makedirs(dest_dir, exist_ok=True)
    if is_symlink_or_junction(dest_dir, strict_reparse=True):
        raise ValueError("Destination folder cannot be a symlink or junction.")

    job_id = f"conv-job-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now_iso = datetime.now(timezone.utc).isoformat()

    items_list = [
        {
            "index": idx,
            "original_path": f.original_path,
            "original_name": f.name,
            "source_format": f.source_format,
            "target_format": "PDF" if norm_target == "MERGE_PDF" else norm_target,
            "status": "QUEUED",
            "progress_pct": 0,
            "output_path": None,
            "output_size_bytes": None,
            "error_message": None,
            "warnings": [],
        }
        for idx, f in enumerate(valid_files)
    ]

    job_state: Dict[str, Any] = {
        "job_id": job_id,
        "status": "QUEUED",
        "target_format": norm_target,
        "conversion_mode": norm_mode,
        "destination_dir": dest_dir,
        "total_files": len(items_list),
        "completed_count": 0,
        "failed_count": 0,
        "cancelled_count": 0,
        "progress_pct": 0,
        "phase_label": f"Queued {len(items_list)} file(s) for {norm_target} conversion...",
        "created_at": now_iso,
        "updated_at": now_iso,
        "items": items_list,
        "warnings": [],
        "cancel_requested": False,
        "error_message": None,
        # Phase 2A: signed-in desktop user of the starting request (None when signed out)
        "user_id": current_local_user_id(),
    }

    with _JOB_LOCK:
        _CONVERSION_JOBS[job_id] = job_state
    _upsert_job_record(job_state, db_path=db_path)

    def _worker() -> None:
        reserved: Set[str] = set()
        terminal_status = "FAILED"
        try:
            with _JOB_LOCK:
                job_state["status"] = "PROCESSING"
                job_state["updated_at"] = datetime.now(timezone.utc).isoformat()

            if norm_target == "MERGE_PDF":
                src_paths = [it["original_path"] for it in items_list]
                with _JOB_LOCK:
                    for it in items_list:
                        it["status"] = "PROCESSING"
                    job_state["phase_label"] = f"Merging {len(src_paths)} files into a single PDF..."
                try:
                    merged_out = _convert_merge_pdf(
                        src_paths,
                        dest_dir,
                        reserved,
                        progress_cb=lambda done: _update_merge_progress(job_state, done),
                    )
                    out_size = os.stat(merged_out, follow_symlinks=False).st_size
                    _save_history_entry(
                        job_id=job_id,
                        original_filename=f"{len(src_paths)} merged files ({os.path.basename(src_paths[0])}...)",
                        original_path=src_paths[0],
                        source_format=inspection.source_format_label,
                        target_format="MERGE_PDF",
                        status="COMPLETED",
                        output_path=merged_out,
                        output_dir=dest_dir,
                        error_message=None,
                        db_path=db_path,
                    )
                    with _JOB_LOCK:
                        for it in items_list:
                            it["status"] = "COMPLETED"
                            it["progress_pct"] = 100
                            it["output_path"] = merged_out
                            it["output_size_bytes"] = out_size
                        job_state["completed_count"] = len(items_list)
                        job_state["progress_pct"] = 100
                        job_state["phase_label"] = f"Merged {len(items_list)} files into {os.path.basename(merged_out)}."
                        job_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                        snapshot = dict(job_state, status="COMPLETED")
                    terminal_status = "COMPLETED"
                    _upsert_job_record(snapshot, db_path=db_path)
                except Exception as merge_err:
                    err_msg = str(merge_err)
                    _save_history_entry(
                        job_id=job_id,
                        original_filename=os.path.basename(src_paths[0]),
                        original_path=src_paths[0],
                        source_format=inspection.source_format_label,
                        target_format="MERGE_PDF",
                        status="FAILED",
                        output_path=None,
                        output_dir=dest_dir,
                        error_message=err_msg,
                        db_path=db_path,
                    )
                    with _JOB_LOCK:
                        for it in items_list:
                            it["status"] = "FAILED"
                            it["error_message"] = err_msg
                        job_state["failed_count"] = len(items_list)
                        job_state["progress_pct"] = 100
                        job_state["error_message"] = err_msg
                        job_state["phase_label"] = f"Merge failed: {err_msg}"
                        job_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                        snapshot = dict(job_state, status="FAILED")
                    terminal_status = "FAILED"
                    _upsert_job_record(snapshot, db_path=db_path)
            else:
                was_cancelled = False
                for idx, item in enumerate(items_list):
                    with _JOB_LOCK:
                        if job_state.get("cancel_requested"):
                            for rem in items_list[idx:]:
                                rem["status"] = "CANCELLED"
                                rem["error_message"] = "Cancelled by user."
                            job_state["cancelled_count"] = len(items_list) - idx
                            job_state["phase_label"] = f"Cancelled ({job_state['completed_count']} completed)."
                            job_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                            was_cancelled = True
                            break
                        item["status"] = "PROCESSING"
                        item["progress_pct"] = 15
                        job_state["phase_label"] = f"Converting {item['original_name']} to {norm_target}..."
                        job_state["updated_at"] = datetime.now(timezone.utc).isoformat()

                    try:
                        # Revalidate source right before processing
                        valid_src = validate_conversion_source_file(item["original_path"])
                        item_warnings: List[str] = []
                        item_report: Dict[str, Any] = {}
                        if item["source_format"] == "PDF" and norm_target == "DOCX":
                            out_path = _convert_pdf_single(
                                valid_src,
                                norm_target,
                                dest_dir,
                                reserved,
                                conversion_mode=job_state.get("conversion_mode") or "editable",
                                warnings_out=item_warnings,
                                report_out=item_report,
                            )
                        else:
                            out_path = _convert_single_item(
                                valid_src,
                                item["source_format"],
                                norm_target,
                                dest_dir,
                                reserved,
                            )
                        if not os.path.isfile(out_path):
                            raise OSError("Output verification failed after finalize.")
                        out_size = os.stat(out_path, follow_symlinks=False).st_size

                        with _JOB_LOCK:
                            item["status"] = "COMPLETED"
                            item["progress_pct"] = 100
                            item["output_path"] = out_path
                            item["output_size_bytes"] = out_size
                            item["warnings"] = item_warnings
                            if item_report.get("quality"):
                                item["quality"] = item_report["quality"]
                            item["extra_outputs"] = [
                                {"path": e["path"], "kind": e["kind"], "label": e["label"]}
                                for e in item_report.get("extra_outputs", [])
                            ]
                            for w in item_warnings:
                                if w not in job_state["warnings"]:
                                    job_state["warnings"].append(w)
                            job_state["completed_count"] += 1

                        _save_history_entry(
                            job_id=job_id,
                            original_filename=item["original_name"],
                            original_path=item["original_path"],
                            source_format=item["source_format"],
                            target_format=norm_target,
                            status="COMPLETED",
                            output_path=out_path,
                            output_dir=os.path.dirname(out_path),
                            error_message=None,
                            db_path=db_path,
                        )
                    except Exception as conv_err:
                        err_msg = str(conv_err)
                        with _JOB_LOCK:
                            item["status"] = "FAILED"
                            item["progress_pct"] = 100
                            item["error_message"] = err_msg
                            job_state["failed_count"] += 1

                        _save_history_entry(
                            job_id=job_id,
                            original_filename=item["original_name"],
                            original_path=item["original_path"],
                            source_format=item["source_format"],
                            target_format=norm_target,
                            status="FAILED",
                            output_path=None,
                            output_dir=dest_dir,
                            error_message=err_msg,
                            db_path=db_path,
                        )

                    with _JOB_LOCK:
                        done_total = (
                            job_state["completed_count"]
                            + job_state["failed_count"]
                            + job_state["cancelled_count"]
                        )
                        job_state["progress_pct"] = min(
                            100, int(round((done_total / max(1, job_state["total_files"])) * 100))
                        )
                        job_state["updated_at"] = datetime.now(timezone.utc).isoformat()

                with _JOB_LOCK:
                    if was_cancelled:
                        terminal_status = "CANCELLED"
                    else:
                        comp = job_state["completed_count"]
                        fail = job_state["failed_count"]
                        if fail == 0 and comp > 0:
                            terminal_status = "COMPLETED"
                        elif comp > 0 and fail > 0:
                            terminal_status = "PARTIALLY_COMPLETED"
                        else:
                            terminal_status = "FAILED"
                        job_state["progress_pct"] = 100
                        job_state["phase_label"] = (
                            f"Finished: {comp} completed, {fail} failed."
                        )
                    job_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                    snapshot = dict(job_state, status=terminal_status)
                _upsert_job_record(snapshot, db_path=db_path)
        except Exception as outer_exc:
            with _JOB_LOCK:
                job_state["error_message"] = str(outer_exc)
                job_state["phase_label"] = f"Conversion error: {outer_exc}"
                job_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                snapshot = dict(job_state, status="FAILED")
            terminal_status = "FAILED"
            _upsert_job_record(snapshot, db_path=db_path)
        finally:
            with _JOB_LOCK:
                job_state["status"] = terminal_status

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()

    with _JOB_LOCK:
        return _job_dict_to_response(job_state)


def _update_merge_progress(job_state: Dict[str, Any], done_files: int) -> None:
    with _JOB_LOCK:
        total = max(1, job_state["total_files"])
        job_state["progress_pct"] = min(95, int(round((done_files / total) * 90)))
        job_state["updated_at"] = datetime.now(timezone.utc).isoformat()


def get_conversion_job_status(
    job_id: str, db_path: Optional[str] = None, owner: OwnerScope = UNSCOPED
) -> ConversionJobStatusResponse:
    """Phase 2B: a job of someone else is reported exactly like a missing one (KeyError)."""
    with _JOB_LOCK:
        job = _CONVERSION_JOBS.get(job_id)
        if job:
            if not owner.allows(job.get("user_id")):
                raise KeyError("Conversion job not found.")
            return _job_dict_to_response(job)

    conn = _get_conv_db(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM conversion_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if not row or not owner.allows(row["user_id"]):
            raise KeyError("Conversion job not found.")
        items = [ConversionItemStatus(**it) for it in json.loads(row["items_json"] or "[]")]
        return ConversionJobStatusResponse(
            job_id=row["job_id"],
            status=row["status"],
            target_format=row["target_format"],
            destination_dir=row["destination_dir"],
            total_files=row["total_files"],
            completed_count=row["completed_count"],
            failed_count=row["failed_count"],
            cancelled_count=row["cancelled_count"],
            progress_pct=row["progress_pct"],
            phase_label=row["phase_label"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            items=items,
            error_message=row["error_message"],
        )
    finally:
        conn.close()


def cancel_conversion_job(job_id: str, owner: OwnerScope = UNSCOPED) -> ConversionJobStatusResponse:
    with _JOB_LOCK:
        job = _CONVERSION_JOBS.get(job_id)
        if not job or not owner.allows(job.get("user_id")):
            raise KeyError("Active conversion job not found.")
        if job["status"] in ("QUEUED", "PROCESSING"):
            job["cancel_requested"] = True
            job["phase_label"] = "Cancelling after current file..."
            job["updated_at"] = datetime.now(timezone.utc).isoformat()
        return _job_dict_to_response(job)


def open_output_folder_safe(folder_or_file_path: str) -> str:
    cleaned = (folder_or_file_path or "").strip()
    if not cleaned:
        raise ValueError("Path cannot be empty.")
    target = os.path.dirname(cleaned) if os.path.isfile(cleaned) else cleaned
    if not os.path.isdir(target):
        raise ValueError("Output folder does not exist on disk.")
    if is_symlink_or_junction(target, strict_reparse=True):
        raise ValueError("Cannot open symbolic link or junction directory.")
    if os.name == "nt":
        os.startfile(os.path.normpath(target))
        return f"Opened '{os.path.normpath(target)}'."
    raise RuntimeError("Direct folder launch is supported on Windows desktop runtime.")


def _norm_key(path: Optional[str]) -> Optional[str]:
    if not path or not isinstance(path, str):
        return None
    try:
        return os.path.normcase(os.path.abspath(str(Path(path.strip()).resolve())))
    except Exception:
        return None


def owned_output_locations(owner: OwnerScope, db_path: Optional[str] = None) -> Tuple[Set[str], Set[str]]:
    """Phase 2B: (output files, output folders) produced by `owner`'s conversions, as
    normalized keys. Used to scope the path-based preview/file/save/open endpoints."""
    files: Set[str] = set()
    folders: Set[str] = set()

    def add(output_path: Optional[str], output_dir: Optional[str]) -> None:
        f = _norm_key(output_path)
        if f:
            files.add(f)
            folders.add(os.path.dirname(f))
        d = _norm_key(output_dir)
        if d:
            folders.add(d)

    def add_item(it: Any) -> None:
        if not isinstance(it, dict):
            return
        add(it.get("output_path"), None)
        for extra in it.get("extra_outputs") or []:  # e.g. the PDF -> DOCX exact-layout copy
            if isinstance(extra, dict):
                add(extra.get("path"), None)

    clause, params = owner.sql("user_id")
    conn = _get_conv_db(db_path)
    try:
        for r in conn.execute(
            f"SELECT output_path, output_dir FROM conversion_history WHERE output_path IS NOT NULL{clause}", params
        ).fetchall():
            add(r["output_path"], r["output_dir"])
        for r in conn.execute(f"SELECT destination_dir, items_json FROM conversion_jobs WHERE 1 = 1{clause}", params).fetchall():
            add(None, r["destination_dir"])
            try:
                for it in json.loads(r["items_json"] or "[]"):
                    add_item(it)
            except (ValueError, AttributeError):
                pass
    finally:
        conn.close()
    with _JOB_LOCK:
        for job in _CONVERSION_JOBS.values():
            if not owner.allows(job.get("user_id")):
                continue
            add(None, job.get("destination_dir"))
            for it in job.get("items") or []:
                add_item(it)
    return files, folders


def is_owned_output(raw_path: str, owner: OwnerScope, *, folder_ok: bool = False, db_path: Optional[str] = None) -> bool:
    """True when `raw_path` is an output of `owner`'s conversions (or, with folder_ok, one
    of their output folders). Always True when the scope is not enforced."""
    if not owner.enforced:
        return True
    key = _norm_key((raw_path or "").strip().strip('"').strip("'"))
    if not key:
        return False
    files, folders = owned_output_locations(owner, db_path)
    return key in files or (folder_ok and key in folders)


def validate_existing_output_file(raw_path: str) -> str:
    """
    Validates a converted output file path for preview, file serving, or Save As.
    Raises FileNotFoundError if missing on disk, ValueError if unsafe/invalid.
    """
    if not raw_path or not isinstance(raw_path, str):
        raise ValueError("Output file path cannot be empty.")
    cleaned = raw_path.strip().strip('"').strip("'").strip()
    if not cleaned:
        raise ValueError("Output file path cannot be empty.")

    if is_device_or_unsafe_path(cleaned) or has_alternate_data_stream(cleaned) or is_unc_path(cleaned):
        raise ValueError("Unsafe path syntax is not permitted.")

    base = os.path.basename(cleaned)
    if is_windows_reserved_name(base) or has_trailing_dots_or_spaces(base):
        raise ValueError("Invalid Windows filename.")

    ext = os.path.splitext(base)[1].lower()
    if ext in EXECUTABLE_AND_SCRIPT_EXTS:
        raise ValueError(f"Executable or script files ({ext}) cannot be served or previewed.")

    if not os.path.exists(cleaned):
        raise FileNotFoundError("Output file could not be found on disk.")

    if is_symlink_or_junction(cleaned, strict_reparse=True):
        raise ValueError("Symbolic links and Windows junctions are not permitted.")

    resolved = str(Path(cleaned).resolve())
    if is_symlink_or_junction(resolved, strict_reparse=True):
        raise ValueError("Resolved path traverses a symbolic link or junction.")
    if not os.path.isfile(resolved):
        raise ValueError("Path is not a regular file.")
    if _is_forbidden_system_path(resolved):
        raise ValueError("System directories are protected and cannot be accessed.")
    return resolved


def generate_safe_output_preview(raw_output_path: str) -> ConversionPreviewResponse:
    """
    Generates a structured, non-executable preview payload for a converted output file.
    HTML/XML/JSON/TXT/MD are returned strictly as plain escaped strings; never executed.
    """
    cleaned = (raw_output_path or "").strip().strip('"').strip("'").strip()
    if not cleaned:
        raise ValueError("Output file path cannot be empty.")

    try:
        resolved = validate_existing_output_file(cleaned)
    except FileNotFoundError:
        fname = os.path.basename(cleaned) or cleaned
        return ConversionPreviewResponse(
            exists=False,
            file_path=cleaned,
            filename=fname,
            extension=os.path.splitext(fname)[1].lower(),
            size_bytes=0,
            size_formatted="0 B",
            preview_type="missing",
            message="This output file no longer exists on disk (it may have been moved or deleted).",
        )

    fname = os.path.basename(resolved)
    ext = os.path.splitext(fname)[1].lower()
    size_bytes = os.stat(resolved, follow_symlinks=False).st_size
    size_formatted = format_size(size_bytes)

    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".svg": "image/svg+xml",
        ".pdf": "application/pdf",
        ".txt": "text/plain; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".log": "text/plain; charset=utf-8",
        ".html": "text/plain; charset=utf-8",
        ".htm": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".xml": "application/xml; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
    mime_type = mime_map.get(ext, "application/octet-stream")

    if ext in RASTER_IMAGE_EXTS:
        w = h = None
        try:
            from PIL import Image

            with Image.open(resolved) as im:
                w, h = im.size
        except Exception:
            pass
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="image",
            mime_type=mime_type,
            image_width=w,
            image_height=h,
        )

    if ext in VECTOR_IMAGE_EXTS:
        w = h = None
        try:
            import pymupdf as fitz

            d = fitz.open(resolved)
            try:
                if d.page_count > 0:
                    r = d.load_page(0).rect
                    w, h = int(round(r.width)), int(round(r.height))
            finally:
                d.close()
        except Exception:
            pass
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="image",
            mime_type=mime_type,
            image_width=w,
            image_height=h,
        )

    if ext == ".pdf":
        import pymupdf as fitz

        d = fitz.open(resolved)
        try:
            pages = d.page_count
        finally:
            d.close()
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="pdf",
            mime_type=mime_type,
            page_count=pages,
            message="Interactive page-by-page PDF preview powered by PyMuPDF." if pages > 0 else "Empty PDF.",
        )

    if ext in (".txt", ".md", ".log", ".html", ".htm", ".json", ".xml"):
        max_chars = 60000
        raw_text = _read_text_with_fallback(resolved)
        truncated = len(raw_text) > max_chars
        snippet = raw_text[:max_chars] if truncated else raw_text
        msg = (
            "HTML source is shown safely as non-executable source text."
            if ext in (".html", ".htm")
            else ("Preview truncated at 60,000 characters." if truncated else None)
        )
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="text",
            mime_type=mime_type,
            text_content=snippet,
            text_truncated=truncated,
            message=msg,
        )

    if ext == ".csv":
        raw_text = _read_text_with_fallback(resolved)
        all_rows = list(csv.reader(raw_text.splitlines()))
        total_rows = len(all_rows)
        headers = [str(c) for c in all_rows[0]] if all_rows else []
        preview_rows = [[str(c) for c in r] for r in all_rows[1:101]]
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="table",
            mime_type=mime_type,
            table_headers=headers,
            table_rows=preview_rows,
            total_table_rows=max(0, total_rows - 1),
            message="Showing first 100 rows." if total_rows > 101 else None,
        )

    if ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(resolved, read_only=True, data_only=True)
        try:
            ws = wb.active
            headers: List[str] = []
            preview_rows: List[List[str]] = []
            total_rows = 0
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                vals = ["" if v is None else str(v) for v in row]
                if idx == 0:
                    headers = vals
                else:
                    total_rows += 1
                    if len(preview_rows) < 100:
                        preview_rows.append(vals)
                if total_rows >= 5000:
                    break
            return ConversionPreviewResponse(
                exists=True,
                file_path=resolved,
                filename=fname,
                extension=ext,
                size_bytes=size_bytes,
                size_formatted=size_formatted,
                preview_type="table",
                mime_type=mime_type,
                table_headers=headers,
                table_rows=preview_rows,
                total_table_rows=total_rows,
                message=f"Active sheet preview ({ws.title}).",
            )
        finally:
            wb.close()

    if ext == ".docx":
        import docx

        word_doc = docx.Document(resolved)
        paras = [p.text.strip() for p in word_doc.paragraphs if p.text.strip()]
        for tbl in word_doc.tables:
            for row in tbl.rows:
                row_txt = "  |  ".join(c.text.strip() for c in row.cells if c.text.strip())
                if row_txt:
                    paras.append(row_txt)
        truncated = len(paras) > 120
        return ConversionPreviewResponse(
            exists=True,
            file_path=resolved,
            filename=fname,
            extension=ext,
            size_bytes=size_bytes,
            size_formatted=size_formatted,
            preview_type="docx",
            mime_type=mime_type,
            docx_paragraphs=paras[:120],
            text_truncated=truncated,
            message="Word document preview rendered directly from the generated DOCX file.",
        )

    if ext == ".pptx":
        try:
            from pptx import Presentation

            prs = Presentation(resolved)
            slide_texts: List[str] = []
            for idx, slide in enumerate(prs.slides, start=1):
                lines = [f"--- Slide {idx} ---"]
                if slide.shapes.title and slide.shapes.title.text.strip():
                    lines.append(f"Title: {slide.shapes.title.text.strip()}")
                for shape in slide.shapes:
                    if slide.shapes.title and shape == slide.shapes.title:
                        continue
                    if shape.has_text_frame:
                        for para in shape.text_frame.paragraphs:
                            if para.text.strip():
                                lines.append(f"• {para.text.strip()}")
                slide_texts.append("\n".join(lines))
            return ConversionPreviewResponse(
                exists=True,
                file_path=resolved,
                filename=fname,
                extension=ext,
                size_bytes=size_bytes,
                size_formatted=size_formatted,
                preview_type="text",
                mime_type=mime_type,
                text_content="\n\n".join(slide_texts) or "(Empty presentation)",
                message=f"Slide deck preview ({len(prs.slides)} slides).",
            )
        except Exception:
            pass

    return ConversionPreviewResponse(
        exists=True,
        file_path=resolved,
        filename=fname,
        extension=ext,
        size_bytes=size_bytes,
        size_formatted=size_formatted,
        preview_type="metadata",
        mime_type=mime_type,
        message="Inline preview is not available for this binary format; use Open File or Save As to inspect.",
    )


def render_pdf_page_png_bytes(raw_pdf_path: str, page_index: int = 0) -> bytes:
    resolved = validate_existing_output_file(raw_pdf_path)
    if os.path.splitext(resolved)[1].lower() != ".pdf":
        raise ValueError("Requested file is not a PDF.")

    import pymupdf as fitz

    doc = fitz.open(resolved)
    try:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("Password-protected PDFs cannot be previewed.")
        if page_index < 0 or page_index >= doc.page_count:
            raise ValueError(f"Page index {page_index} out of range (1..{doc.page_count}).")
        page = doc.load_page(page_index)
        rect = page.rect
        max_dim = max(rect.width, rect.height, 1.0)
        zoom = min(2.0, 144.0 / 72.0)
        if max_dim * zoom > 2200.0:
            zoom = 2200.0 / max_dim
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


def _prompt_native_save_as_path(source_file: str) -> Optional[str]:
    import tkinter as tk
    from tkinter import filedialog

    ext = os.path.splitext(source_file)[1]
    fname = os.path.basename(source_file)
    root = tk.Tk()
    try:
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        picked = filedialog.asksaveasfilename(
            parent=root,
            title="Save Converted File As",
            initialdir=os.path.dirname(source_file),
            initialfile=fname,
            defaultextension=ext or None,
            filetypes=[(f"{ext.lstrip('.').upper()} File", f"*{ext}"), ("All Files", "*.*")] if ext else [("All Files", "*.*")],
            confirmoverwrite=False,
        )
        return picked.strip() if picked and picked.strip() else None
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def save_converted_file_as(
    source_output_path: str,
    destination_path: Optional[str] = None,
    confirm_overwrite: bool = False,
) -> SaveAsResponse:
    """
    Copies an already-converted output file to a user-chosen destination safely.
    - Keeps the original converted file completely intact.
    - Opens a native Save As dialog when `destination_path` is omitted.
    - Requires explicit `confirm_overwrite=True` before replacing an existing file.
    """
    src = validate_existing_output_file(source_output_path)

    chosen = (destination_path or "").strip().strip('"').strip("'").strip()
    if not chosen:
        chosen = _prompt_native_save_as_path(src) or ""
        if not chosen:
            return SaveAsResponse(
                saved=False,
                cancelled=True,
                message="Save As cancelled.",
            )

    if is_device_or_unsafe_path(chosen) or has_alternate_data_stream(chosen) or is_unc_path(chosen):
        raise ValueError("Unsafe destination path syntax is not allowed.")

    base = os.path.basename(chosen)
    if not base or is_windows_reserved_name(base) or has_trailing_dots_or_spaces(base):
        raise ValueError("Invalid destination filename.")

    dest_ext = os.path.splitext(base)[1].lower()
    if dest_ext in EXECUTABLE_AND_SCRIPT_EXTS:
        raise ValueError(f"Refusing to save as executable/script extension '{dest_ext}'.")

    dest_resolved = os.path.normpath(str(Path(chosen).resolve()))
    if _is_forbidden_system_path(dest_resolved):
        raise ValueError("System directories cannot be used as a Save As destination.")

    if os.path.normcase(os.path.abspath(dest_resolved)) == os.path.normcase(os.path.abspath(src)):
        raise ValueError("Save As destination cannot match the existing converted file path.")

    dest_dir = os.path.dirname(dest_resolved)
    if not dest_dir:
        raise ValueError("Invalid destination folder.")
    if os.path.exists(dest_dir) and is_symlink_or_junction(dest_dir, strict_reparse=True):
        raise ValueError("Destination folder cannot be a symbolic link or junction.")
    if os.path.exists(dest_resolved):
        if is_symlink_or_junction(dest_resolved, strict_reparse=True):
            raise ValueError("Cannot overwrite a symbolic link or junction.")
        if os.path.isdir(dest_resolved):
            raise ValueError("Destination path points to a directory, not a file.")
        if not confirm_overwrite:
            return SaveAsResponse(
                saved=False,
                cancelled=False,
                needs_confirmation=True,
                destination_path=dest_resolved,
                message=f"'{base}' already exists. Confirm overwrite to replace it?",
            )

    os.makedirs(dest_dir, exist_ok=True)
    if is_symlink_or_junction(dest_dir, strict_reparse=True):
        raise ValueError("Destination folder cannot be a symbolic link or junction.")

    temp_copy = make_temp_output_path(dest_dir, os.path.splitext(dest_resolved)[1] or ".tmp")
    try:
        shutil.copy2(src, temp_copy)
        src_size = os.stat(src, follow_symlinks=False).st_size
        tmp_size = os.stat(temp_copy, follow_symlinks=False).st_size
        if src_size != tmp_size:
            raise OSError("Copied file size verification mismatch.")
        os.replace(temp_copy, dest_resolved)
        final_size = os.stat(dest_resolved, follow_symlinks=False).st_size
        return SaveAsResponse(
            saved=True,
            cancelled=False,
            needs_confirmation=False,
            destination_path=dest_resolved,
            size_bytes=final_size,
            message=f"Saved copy to '{dest_resolved}'.",
        )
    finally:
        if os.path.exists(temp_copy):
            try:
                os.remove(temp_copy)
            except OSError:
                pass
