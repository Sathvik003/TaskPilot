"""
Automated Verification Suite for TaskPilot File Converter
-------------------------------------------------------
Runs exclusively inside isolated temporary directories (never touches real user folders
or production databases). Verifies:
1. Supported format conversions (PNG<->JPG<->WEBP<->GIF, Image->PDF, Multi-Image Merge PDF,
   PDF->TXT/PNG/JPG/DOCX, Multi-PDF Merge, DOCX->TXT, CSV<->XLSX, TXT->PDF/DOCX).
2. Honest capability discovery (LibreOffice optional detection without false positives).
3. Non-destructive invariants (originals never deleted/altered, no destination overwrites).
4. Destination collision handling (` (1)`, ` (2)` disambiguation).
5. Protected folder & security enforcement (rejects Desktop\\Duplicates, Desktop\\Empty Section,
   .TaskPilot_Quarantine, category folders, executables, symlinks, 0-byte, and corrupted inputs).
6. Background conversion job lifecycle, polling progress, temp-file cleanup, and isolated SQLite history.
7. Auth-token protection on `/conversion/jobs` mutating endpoints.
"""

import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conversion.conversion_routes import (
    create_conversion_job,
    read_conversion_output_file,
    read_conversion_pdf_page,
    read_conversion_preview,
    router as conv_router,
    save_conversion_output_as,
)
from conversion.conversion_schemas import SaveAsRequest, StartConversionJobRequest
from conversion.conversion_service import (
    generate_safe_output_preview,
    get_conversion_capabilities,
    get_conversion_job_status,
    inspect_files_for_conversion,
    list_conversion_history,
    render_pdf_page_png_bytes,
    save_converted_file_as,
    start_conversion_job,
)
from conversion.conversion_validators import (
    get_default_converted_dir,
    validate_conversion_destination_dir,
)
from organizer.auth import _reset_auth_token_for_testing, get_auth_token, verify_auth_token
from organizer.router import retrieve_auth_token


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _wait_job(job_id: str, db_path: str, timeout_s: float = 15.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = get_conversion_job_status(job_id, db_path=db_path)
        if st.status not in ("QUEUED", "PROCESSING"):
            return st
        time.sleep(0.08)
    raise TimeoutError(f"Conversion job {job_id} did not finish within {timeout_s}s.")


class TestFileConverter(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name).resolve()
        self.src_dir = str(self.base / "Sources")
        self.mock_desktop = str(self.base / "MockDesktop")
        self.out_dir = str(self.base / "ConvertedOut")
        self.db_path = str(self.base / "test_conv.db")
        os.makedirs(self.src_dir, exist_ok=True)
        os.makedirs(self.mock_desktop, exist_ok=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_png(self, name: str, color=(60, 120, 220, 200)) -> str:
        p = os.path.join(self.src_dir, name)
        img = Image.new("RGBA", (64, 48), color)
        img.save(p, format="PNG")
        return str(Path(p).resolve())

    def test_01_capabilities_and_default_desktop_destination(self):
        caps = get_conversion_capabilities(desktop_override=self.mock_desktop)
        self.assertTrue(caps.python_libraries["pillow"])
        self.assertTrue(caps.python_libraries["pymupdf"])
        self.assertTrue(caps.python_libraries["python_docx"])
        self.assertTrue(caps.python_libraries["openpyxl"])
        self.assertEqual(
            caps.default_destination,
            os.path.normpath(os.path.join(self.mock_desktop, "TaskPilot Converted")),
        )
        # Ensure folder wasn't created prematurely during capability check
        self.assertFalse(os.path.exists(caps.default_destination))

    def test_02_protected_destination_and_bad_input_rejection(self):
        # Forbid Desktop\Duplicates, Desktop\Empty Section, Quarantine, and category folder names
        dups = os.path.join(self.mock_desktop, "Duplicates")
        empty_sec = os.path.join(self.mock_desktop, "Empty Section")
        quarantine = os.path.join(self.mock_desktop, ".TaskPilot_Quarantine")
        cat_dir = os.path.join(self.base, "Images")

        for bad_dest in (dups, empty_sec, quarantine, cat_dir):
            with self.assertRaises(ValueError):
                validate_conversion_destination_dir(bad_dest, desktop_override=self.mock_desktop)

        # Reject zero-byte, corrupted image, and unsupported/executable files
        zero_p = os.path.join(self.src_dir, "zero.png")
        corrupt_p = os.path.join(self.src_dir, "corrupt.png")
        exe_p = os.path.join(self.src_dir, "installer.exe")
        for path, data in ((zero_p, b""), (corrupt_p, b"not-a-png-header"), (exe_p, b"MZfake")):
            with open(path, "wb") as f:
                f.write(data)

        insp = inspect_files_for_conversion([zero_p, corrupt_p, exe_p], desktop_override=self.mock_desktop)
        self.assertEqual(insp.valid_count, 0)
        self.assertEqual(insp.invalid_count, 3)
        self.assertEqual(insp.compatible_targets, [])

    def test_03_image_conversions_collision_safety_and_original_integrity(self):
        png_path = self._make_png("sample.png")
        orig_hash = _sha256(png_path)

        # Verify incompatible target blocked on inspect/start
        insp = inspect_files_for_conversion([png_path], desktop_override=self.mock_desktop)
        target_keys = {t.target_format for t in insp.compatible_targets}
        self.assertTrue({"JPG", "WEBP", "GIF", "PDF"}.issubset(target_keys))
        self.assertNotIn("XLSX", target_keys)

        # Pre-seed an existing sample.jpg in out_dir so collision handling triggers without overwrite
        os.makedirs(self.out_dir, exist_ok=True)
        existing_jpg = os.path.join(self.out_dir, "sample.jpg")
        with open(existing_jpg, "wb") as f:
            f.write(b"KEEP_EXISTING_FILE")

        job1 = start_conversion_job(
            file_paths=[png_path],
            target_format="JPG",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done1 = _wait_job(job1.job_id, self.db_path)
        self.assertEqual(done1.status, "COMPLETED")
        self.assertEqual(done1.completed_count, 1)
        out1 = done1.items[0].output_path
        self.assertEqual(os.path.basename(out1), "sample (1).jpg")

        # Existing file untouched & original intact
        with open(existing_jpg, "rb") as f:
            self.assertEqual(f.read(), b"KEEP_EXISTING_FILE")
        self.assertEqual(_sha256(png_path), orig_hash)

        # Also verify WEBP, GIF, and single Image -> PDF
        for tgt in ("WEBP", "GIF", "PDF"):
            j = start_conversion_job(
                file_paths=[png_path],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            d = _wait_job(j.job_id, self.db_path)
            self.assertEqual(d.status, "COMPLETED")
            self.assertTrue(os.path.isfile(d.items[0].output_path))

        # No stray temp files left behind
        strays = [n for n in os.listdir(self.out_dir) if n.startswith(".taskpilot_conv_tmp_")]
        self.assertEqual(strays, [])

    def test_04_multi_image_merge_pdf_and_pdf_roundtrip_targets(self):
        p1 = self._make_png("page_one.png", color=(200, 60, 60, 255))
        p2 = self._make_png("page_two.png", color=(60, 180, 90, 255))

        insp = inspect_files_for_conversion([p1, p2], desktop_override=self.mock_desktop)
        self.assertIn("MERGE_PDF", {t.target_format for t in insp.compatible_targets})

        # Merge both images into one 2-page PDF
        merge_job = start_conversion_job(
            file_paths=[p1, p2],
            target_format="MERGE_PDF",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        merge_done = _wait_job(merge_job.job_id, self.db_path)
        self.assertEqual(merge_done.status, "COMPLETED")
        merged_pdf = merge_done.items[0].output_path
        self.assertTrue(merged_pdf.endswith(".pdf"))

        import pymupdf

        pdf_doc = pymupdf.open(merged_pdf)
        self.assertEqual(pdf_doc.page_count, 2)
        pdf_doc.close()

        # Render multi-page PDF to PNGs
        img_job = start_conversion_job(
            file_paths=[merged_pdf],
            target_format="PNG",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        img_done = _wait_job(img_job.job_id, self.db_path)
        self.assertEqual(img_done.status, "COMPLETED")
        self.assertTrue(os.path.isfile(os.path.join(self.out_dir, "page_one_merged_page_1.png")))
        self.assertTrue(os.path.isfile(os.path.join(self.out_dir, "page_one_merged_page_2.png")))

    def test_05_txt_pdf_docx_and_csv_xlsx_roundtrip_plus_history(self):
        txt_path = os.path.join(self.src_dir, "notes.txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write("TaskPilot Verification Line 1\nSecond line for DOCX and PDF extraction.\n")

        # TXT -> PDF -> TXT & DOCX
        pdf_job = start_conversion_job(
            file_paths=[txt_path],
            target_format="PDF",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        pdf_done = _wait_job(pdf_job.job_id, self.db_path)
        self.assertEqual(pdf_done.status, "COMPLETED")
        out_pdf = pdf_done.items[0].output_path

        for pdf_target in ("TXT", "DOCX"):
            j = start_conversion_job(
                file_paths=[out_pdf],
                target_format=pdf_target,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            d = _wait_job(j.job_id, self.db_path)
            self.assertEqual(d.status, "COMPLETED")
            if pdf_target == "TXT":
                with open(d.items[0].output_path, "r", encoding="utf-8") as tf:
                    self.assertIn("TaskPilot Verification Line 1", tf.read())
            else:
                import docx
                doc_out = docx.Document(d.items[0].output_path)
                # First converted DOCX output may be usable
                j_docx_txt = start_conversion_job(
                    file_paths=[d.items[0].output_path],
                    target_format="TXT",
                    destination_dir=self.out_dir,
                    desktop_override=self.mock_desktop,
                    db_path=self.db_path,
                )
                d_txt = _wait_job(j_docx_txt.job_id, self.db_path)
                self.assertEqual(d_txt.status, "COMPLETED")
                self.assertTrue(len(doc_out.paragraphs) > 0)

        # CSV -> XLSX -> CSV
        csv_path = os.path.join(self.src_dir, "table.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            f.write("Name,Count\nDocs,42\nImages,18\n")

        x_job = start_conversion_job(
            file_paths=[csv_path],
            target_format="XLSX",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        x_done = _wait_job(x_job.job_id, self.db_path)
        self.assertEqual(x_done.status, "COMPLETED")
        out_xlsx = x_done.items[0].output_path

        c_job = start_conversion_job(
            file_paths=[out_xlsx],
            target_format="CSV",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        c_done = _wait_job(c_job.job_id, self.db_path)
        self.assertEqual(c_done.status, "COMPLETED")
        with open(c_done.items[0].output_path, "r", encoding="utf-8") as cf:
            content = cf.read()
            self.assertIn("Docs,42", content)

        # Verify isolated conversion history records exist and never falsely claim COMPLETED
        history = list_conversion_history(limit=20, db_path=self.db_path)
        self.assertGreaterEqual(len(history), 5)
        for entry in history:
            if entry.status == "COMPLETED":
                self.assertTrue(os.path.isfile(entry.output_path))

    def test_06_default_desktop_converted_folder_isolation_and_auth(self):
        png_path = self._make_png("desktop_test.png")
        with patch("organizer.utils._query_windows_shell_desktop", return_value=self.mock_desktop):
            default_dir = get_default_converted_dir()
            self.assertEqual(
                default_dir,
                os.path.normpath(os.path.join(self.mock_desktop, "TaskPilot Converted")),
            )

        job = start_conversion_job(
            file_paths=[png_path],
            target_format="WEBP",
            destination_dir=None,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done = _wait_job(job.job_id, self.db_path)
        self.assertEqual(done.status, "COMPLETED")
        self.assertTrue(done.items[0].output_path.startswith(os.path.join(self.mock_desktop, "TaskPilot Converted")))
        self.assertFalse(os.path.exists(os.path.join(self.mock_desktop, "Duplicates")))
        self.assertFalse(os.path.exists(os.path.join(self.mock_desktop, "Empty Section")))

        # Verify /conversion/jobs requires valid local auth token
        job_routes = [r for r in conv_router.routes if getattr(r, "path", "") == "/conversion/jobs"]
        self.assertTrue(len(job_routes) > 0)
        dep_calls = [d.call for d in job_routes[0].dependant.dependencies]
        self.assertIn(verify_auth_token, dep_calls)

        with self.assertRaises(HTTPException) as cm:
            verify_auth_token("bad-token")
        self.assertEqual(cm.exception.status_code, 401)
        tok = get_auth_token()
        self.assertEqual(verify_auth_token(tok), tok)

    def test_07_pptx_conversions_txt_pdf_png_and_legacy_ppt_guard(self):
        from pptx import Presentation
        import pymupdf as fitz

        pptx_path = str(Path(os.path.join(self.src_dir, "deck.pptx")).resolve())
        prs = Presentation()
        s1 = prs.slides.add_slide(prs.slide_layouts[1])
        s1.shapes.title.text = "Quarterly Review"
        s1.placeholders[1].text = "Revenue up 24%\nCosts flat"
        s1.notes_slide.notes_text_frame.text = "Speaker note alpha"

        s2 = prs.slides.add_slide(prs.slide_layouts[5])
        s2.shapes.title.text = "Metrics Table"
        tbl = s2.shapes.add_table(2, 2, 100000, 1500000, 4000000, 1000000).table
        tbl.cell(0, 0).text = "KPI"
        tbl.cell(0, 1).text = "Value"
        tbl.cell(1, 0).text = "NPS"
        tbl.cell(1, 1).text = "68"
        prs.save(pptx_path)

        insp = inspect_files_for_conversion([pptx_path], desktop_override=self.mock_desktop)
        self.assertEqual(insp.valid_count, 1)
        tkeys = {opt.target_format for opt in insp.compatible_targets}
        self.assertTrue({"TXT", "PDF", "PNG"}.issubset(tkeys))

        for tgt in ("TXT", "PDF", "PNG"):
            j = start_conversion_job(
                file_paths=[pptx_path],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            done = _wait_job(j.job_id, self.db_path)
            self.assertEqual(done.status, "COMPLETED")
            out_p = done.items[0].output_path
            self.assertTrue(os.path.isfile(out_p))
            if tgt == "TXT":
                txt = Path(out_p).read_text(encoding="utf-8")
                self.assertIn("Quarterly Review", txt)
                self.assertIn("Speaker note alpha", txt)
            elif tgt == "PDF":
                d = fitz.open(out_p)
                self.assertEqual(d.page_count, 2)
                d.close()
            elif tgt == "PNG":
                with Image.open(out_p) as im:
                    self.assertGreater(im.width, 100)
                self.assertTrue(os.path.isfile(os.path.join(self.out_dir, "deck_slide_2.png")))

        # Legacy .ppt without LibreOffice must honestly fail validation (never advertise fake support)
        legacy_ppt = os.path.join(self.src_dir, "legacy.ppt")
        with open(legacy_ppt, "wb") as f:
            f.write(b"fake-binary-ppt-bytes")
        with patch("conversion.conversion_service._find_libreoffice_binary", return_value=None):
            bad_insp = inspect_files_for_conversion([legacy_ppt], desktop_override=self.mock_desktop)
            self.assertEqual(bad_insp.valid_count, 0)
            self.assertIn("LibreOffice", bad_insp.files[0].error_message)

    def test_08_svg_and_bmp_image_conversions(self):
        import pymupdf as fitz

        svg_path = os.path.join(self.src_dir, "badge.svg")
        with open(svg_path, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="#7770E8"/></svg>')

        insp = inspect_files_for_conversion([svg_path], desktop_override=self.mock_desktop)
        self.assertEqual(insp.valid_count, 1)
        self.assertEqual(set(insp.files[0].supported_targets), {"PNG", "JPG", "WEBP", "PDF"})

        for tgt in ("PNG", "JPG", "WEBP", "PDF"):
            j = start_conversion_job(
                file_paths=[svg_path],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            done = _wait_job(j.job_id, self.db_path)
            self.assertEqual(done.status, "COMPLETED")
            out_p = done.items[0].output_path
            if tgt == "PDF":
                d = fitz.open(out_p)
                self.assertEqual(d.page_count, 1)
                d.close()
            else:
                with Image.open(out_p) as im:
                    im.verify()

        # XXE DOCTYPE SVG must be rejected
        bad_svg = os.path.join(self.src_dir, "unsafe.svg")
        with open(bad_svg, "w", encoding="utf-8") as f:
            f.write('<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg width="10" height="10"></svg>')
        bad_insp = inspect_files_for_conversion([bad_svg], desktop_override=self.mock_desktop)
        self.assertEqual(bad_insp.valid_count, 0)

        # PNG -> BMP roundtrip
        png_path = self._make_png("bmp_src.png")
        j_bmp = start_conversion_job(
            file_paths=[png_path],
            target_format="BMP",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_bmp = _wait_job(j_bmp.job_id, self.db_path)
        self.assertEqual(done_bmp.status, "COMPLETED")
        with Image.open(done_bmp.items[0].output_path) as bm:
            self.assertEqual(bm.format, "BMP")

    def test_09_text_md_html_json_xml_conversions_and_xxe_safety(self):
        import json

        # Prose TXT must NOT offer CSV; tabular TXT MUST offer CSV
        prose_txt = os.path.join(self.src_dir, "prose.txt")
        with open(prose_txt, "w", encoding="utf-8") as f:
            f.write("# Heading\nHello <script>alert(1)</script> world\n")
        prose_insp = inspect_files_for_conversion([prose_txt], desktop_override=self.mock_desktop)
        self.assertNotIn("CSV", prose_insp.files[0].supported_targets)
        self.assertIn("HTML", prose_insp.files[0].supported_targets)

        j_html = start_conversion_job(
            file_paths=[prose_txt],
            target_format="HTML",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_html = _wait_job(j_html.job_id, self.db_path)
        self.assertEqual(done_html.status, "COMPLETED")
        html_out = Path(done_html.items[0].output_path).read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)

        tab_txt = os.path.join(self.src_dir, "tabular.txt")
        with open(tab_txt, "w", encoding="utf-8") as f:
            f.write("name\tscore\nAlice\t95\nBob\t88\n")
        tab_insp = inspect_files_for_conversion([tab_txt], desktop_override=self.mock_desktop)
        self.assertIn("CSV", tab_insp.files[0].supported_targets)
        j_csv = start_conversion_job(
            file_paths=[tab_txt],
            target_format="CSV",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_csv = _wait_job(j_csv.job_id, self.db_path)
        self.assertEqual(done_csv.status, "COMPLETED")
        self.assertIn("Alice,95", Path(done_csv.items[0].output_path).read_text(encoding="utf-8"))

        # HTML -> TXT & MD (must strip script/style)
        html_src = os.path.join(self.src_dir, "page.html")
        with open(html_src, "w", encoding="utf-8") as f:
            f.write("<html><head><script>bad()</script></head><body><h1>Title</h1><p>Clean body</p></body></html>")
        for tgt in ("TXT", "MD"):
            jh = start_conversion_job(
                file_paths=[html_src],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            dh = _wait_job(jh.job_id, self.db_path)
            self.assertEqual(dh.status, "COMPLETED")
            out_txt = Path(dh.items[0].output_path).read_text(encoding="utf-8")
            self.assertIn("Clean body", out_txt)
            self.assertNotIn("bad()", out_txt)

        # JSON -> CSV / XLSX vs non-tabular JSON -> TXT only
        tab_json = os.path.join(self.src_dir, "records.json")
        with open(tab_json, "w", encoding="utf-8") as f:
            json.dump([{"id": 1, "city": "Tokyo"}, {"id": 2, "city": "London"}], f)
        obj_json = os.path.join(self.src_dir, "config.json")
        with open(obj_json, "w", encoding="utf-8") as f:
            json.dump({"theme": "dark"}, f)
        self.assertIn("XLSX", inspect_files_for_conversion([tab_json], desktop_override=self.mock_desktop).files[0].supported_targets)
        self.assertEqual(["TXT"], inspect_files_for_conversion([obj_json], desktop_override=self.mock_desktop).files[0].supported_targets)

        jx = start_conversion_job(
            file_paths=[tab_json],
            target_format="XLSX",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        self.assertEqual(_wait_job(jx.job_id, self.db_path).status, "COMPLETED")

        # XML -> JSON & TXT + XXE rejection
        xml_src = os.path.join(self.src_dir, "catalog.xml")
        with open(xml_src, "w", encoding="utf-8") as f:
            f.write("<catalog><item id='7'>Notebook</item></catalog>")
        j_xml = start_conversion_job(
            file_paths=[xml_src],
            target_format="JSON",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        d_xml = _wait_job(j_xml.job_id, self.db_path)
        self.assertEqual(d_xml.status, "COMPLETED")
        parsed_xml_json = json.loads(Path(d_xml.items[0].output_path).read_text(encoding="utf-8"))
        self.assertEqual(parsed_xml_json["catalog"]["item"]["#text"], "Notebook")

        bad_xml = os.path.join(self.src_dir, "xxe.xml")
        with open(bad_xml, "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x SYSTEM "file:///c:/win.ini">]><foo>&x;</foo>')
        self.assertEqual(inspect_files_for_conversion([bad_xml], desktop_override=self.mock_desktop).valid_count, 0)

    def test_10_docx_and_spreadsheet_expanded_conversions(self):
        import docx
        import openpyxl

        docx_path = os.path.join(self.src_dir, "spec.docx")
        d = docx.Document()
        d.add_heading("Architecture", level=1)
        d.add_paragraph("Offline conversion pipeline.")
        d.save(docx_path)

        for tgt in ("MD", "HTML", "PDF"):
            j = start_conversion_job(
                file_paths=[docx_path],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            done = _wait_job(j.job_id, self.db_path)
            self.assertEqual(done.status, "COMPLETED")
            self.assertTrue(os.path.isfile(done.items[0].output_path))

        xlsx_path = os.path.join(self.src_dir, "ledger.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Account", "Amount"])
        ws.append(["Cloud", 420])
        wb.save(xlsx_path)
        wb.close()

        for tgt in ("JSON", "HTML", "TXT", "PDF"):
            j = start_conversion_job(
                file_paths=[xlsx_path],
                target_format=tgt,
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            done = _wait_job(j.job_id, self.db_path)
            self.assertEqual(done.status, "COMPLETED")
            self.assertTrue(os.path.isfile(done.items[0].output_path))

    def test_11_safe_output_preview_pdf_pages_and_missing_file(self):
        txt_file = os.path.join(self.out_dir, "note.html")
        os.makedirs(self.out_dir, exist_ok=True)
        with open(txt_file, "w", encoding="utf-8") as f:
            f.write("<html><body><script>evil()</script><p>Preview</p></body></html>")

        prev_html = generate_safe_output_preview(txt_file)
        self.assertTrue(prev_html.exists)
        self.assertEqual(prev_html.preview_type, "text")
        self.assertIn("<script>evil()</script>", prev_html.text_content)

        # Multi-page PDF preview via PNG page renderer + FastAPI TestClient
        png1 = self._make_png("p1.png")
        png2 = self._make_png("p2.png", color=(20, 200, 120, 255))
        jm = start_conversion_job(
            file_paths=[png1, png2],
            target_format="MERGE_PDF",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        dm = _wait_job(jm.job_id, self.db_path)
        pdf_out = dm.items[0].output_path

        prev_pdf = generate_safe_output_preview(pdf_out)
        self.assertTrue(prev_pdf.exists)
        self.assertEqual(prev_pdf.preview_type, "pdf")
        self.assertEqual(prev_pdf.page_count, 2)

        png_bytes = render_pdf_page_png_bytes(pdf_out, page_index=1)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))

        # Test route handlers directly (sandbox blocks TestClient's asyncio socketpair)
        res_prev = read_conversion_preview(path=pdf_out)
        self.assertEqual(res_prev.page_count, 2)

        res_page = read_conversion_pdf_page(path=pdf_out, page=1)
        self.assertEqual(res_page.media_type, "image/png")
        self.assertEqual(res_page.headers.get("x-content-type-options"), "nosniff")
        self.assertTrue(res_page.body.startswith(b"\x89PNG"))

        res_file = read_conversion_output_file(path=txt_file, download=False)
        self.assertEqual(res_file.media_type, "text/plain; charset=utf-8")
        self.assertEqual(res_file.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(res_file.headers.get("content-security-policy"), "sandbox")

        # Missing file must report exists=False cleanly on preview and 404 on /file and /pdf-page
        missing = os.path.join(self.out_dir, "deleted_file.pdf")
        prev_missing = generate_safe_output_preview(missing)
        self.assertFalse(prev_missing.exists)
        self.assertEqual(prev_missing.preview_type, "missing")
        with self.assertRaises(HTTPException) as cm_file:
            read_conversion_output_file(path=missing, download=False)
        self.assertEqual(cm_file.exception.status_code, 404)
        with self.assertRaises(HTTPException) as cm_pdf:
            read_conversion_pdf_page(path=missing, page=0)
        self.assertEqual(cm_pdf.exception.status_code, 404)

    def test_12_save_as_overwrite_guard_and_batch_partial_failure(self):
        png_path = self._make_png("save_src.png")
        j = start_conversion_job(
            file_paths=[png_path],
            target_format="JPG",
            destination_dir=self.out_dir,
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done = _wait_job(j.job_id, self.db_path)
        out_jpg = done.items[0].output_path
        src_hash = _sha256(out_jpg)

        # Verify /conversion/save-as is auth-protected
        save_routes = [r for r in conv_router.routes if getattr(r, "path", "") == "/conversion/save-as"]
        self.assertTrue(len(save_routes) > 0)
        self.assertIn(verify_auth_token, [d.call for d in save_routes[0].dependant.dependencies])

        save_dir = str(self.base / "ExportedCopies")
        os.makedirs(save_dir, exist_ok=True)
        copy_dest = os.path.join(save_dir, "renamed_copy.jpg")

        res1 = save_converted_file_as(out_jpg, destination_path=copy_dest, confirm_overwrite=False)
        self.assertTrue(res1.saved)
        self.assertEqual(_sha256(copy_dest), src_hash)
        self.assertEqual(_sha256(out_jpg), src_hash)

        # Existing destination requires explicit confirm_overwrite=True
        existing_dest = os.path.join(save_dir, "existing.jpg")
        with open(existing_dest, "wb") as f:
            f.write(b"EXISTING_BYTES_KEEP_ME")
        res_need = save_converted_file_as(out_jpg, destination_path=existing_dest, confirm_overwrite=False)
        self.assertFalse(res_need.saved)
        self.assertTrue(res_need.needs_confirmation)
        self.assertEqual(Path(existing_dest).read_bytes(), b"EXISTING_BYTES_KEEP_ME")

        res_over = save_converted_file_as(out_jpg, destination_path=existing_dest, confirm_overwrite=True)
        self.assertTrue(res_over.saved)
        self.assertEqual(_sha256(existing_dest), src_hash)

        # Partial batch failure must report PARTIALLY_COMPLETED cleanly without hiding error
        good_txt = os.path.join(self.src_dir, "good.txt")
        vanished_txt = os.path.join(self.src_dir, "vanished.txt")
        with open(good_txt, "w", encoding="utf-8") as f:
            f.write("OK content\n")
        with open(vanished_txt, "w", encoding="utf-8") as f:
            f.write("Will vanish during processing\n")

        from conversion import conversion_service as cs
        orig_convert = cs._convert_single_item

        def _flaky_convert(src_p, src_f, tgt_f, d_dir, rsv):
            if os.path.basename(src_p) == "vanished.txt":
                raise OSError("Simulated conversion failure for vanished.txt")
            return orig_convert(src_p, src_f, tgt_f, d_dir, rsv)

        with patch.object(cs, "_convert_single_item", side_effect=_flaky_convert):
            batch_job = start_conversion_job(
                file_paths=[good_txt, vanished_txt],
                target_format="PDF",
                destination_dir=self.out_dir,
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
            )
            batch_done = _wait_job(batch_job.job_id, self.db_path)

        self.assertEqual(batch_done.status, "PARTIALLY_COMPLETED")
        self.assertEqual(batch_done.completed_count, 1)
        self.assertEqual(batch_done.failed_count, 1)
        self.assertEqual(batch_done.items[0].status, "COMPLETED")
        self.assertEqual(batch_done.items[1].status, "FAILED")
        self.assertIn("Simulated conversion failure", batch_done.items[1].error_message)

    def test_13_shared_auth_enforcement_across_all_protected_conversion_endpoints_and_pdf_docx(self):
        import docx
        import pymupdf as fitz

        # 1. Every mutating/native-action conversion route must enforce verify_auth_token
        expected_protected = {
            "/conversion/jobs",
            "/conversion/jobs/{job_id}/cancel",
            "/conversion/open-folder",
            "/conversion/save-as",
        }
        found_protected = set()
        for route in conv_router.routes:
            path = getattr(route, "path", "")
            if path in expected_protected:
                dep_calls = [d.call for d in route.dependant.dependencies]
                self.assertIn(
                    verify_auth_token,
                    dep_calls,
                    f"Route {path} must enforce verify_auth_token dependency.",
                )
                found_protected.add(path)
        self.assertEqual(found_protected, expected_protected)

        # 2. Simulate backend restart/token rotation: old token must be rejected, fresh token accepted
        old_token = retrieve_auth_token()["token"]
        self.assertEqual(verify_auth_token(old_token), old_token)

        new_token = _reset_auth_token_for_testing()
        self.assertNotEqual(old_token, new_token)
        with self.assertRaises(HTTPException) as cm_stale:
            verify_auth_token(old_token)
        self.assertEqual(cm_stale.exception.status_code, 401)
        self.assertIn("invalid authorization token", cm_stale.exception.detail.lower())

        with self.assertRaises(HTTPException) as cm_missing:
            verify_auth_token(None)
        self.assertEqual(cm_missing.exception.status_code, 401)

        fetched_token = retrieve_auth_token()["token"]
        self.assertEqual(verify_auth_token(fetched_token), fetched_token)

        # 3. Execute real PDF -> DOCX workflow through authenticated route dependency + Preview + Save As
        pdf_path = str(Path(os.path.join(self.src_dir, "report_auth.pdf")).resolve())
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 90), "TaskPilot Authenticated PDF to DOCX Verification", fontsize=13)
        doc.save(pdf_path)
        doc.close()
        orig_pdf_hash = _sha256(pdf_path)

        with patch("conversion.conversion_routes.start_conversion_job") as mock_start:
            mock_start.side_effect = lambda **kw: start_conversion_job(
                desktop_override=self.mock_desktop,
                db_path=self.db_path,
                **kw,
            )
            started = create_conversion_job(
                StartConversionJobRequest(
                    file_paths=[pdf_path],
                    target_format="DOCX",
                    destination_dir=self.out_dir,
                ),
                _token=verify_auth_token(fetched_token),
            )

        done = _wait_job(started.job_id, self.db_path)
        self.assertEqual(done.status, "COMPLETED")
        out_docx = done.items[0].output_path
        self.assertTrue(os.path.isfile(out_docx))
        self.assertEqual(_sha256(pdf_path), orig_pdf_hash)

        parsed_docx = docx.Document(out_docx)
        joined_text = "\n".join(p.text for p in parsed_docx.paragraphs)
        self.assertIn("TaskPilot Authenticated PDF to DOCX Verification", joined_text)

        preview = read_conversion_preview(path=out_docx)
        self.assertTrue(preview.exists)
        self.assertEqual(preview.preview_type, "docx")

        export_dir = str(self.base / "AuthSaveAsDest")
        os.makedirs(export_dir, exist_ok=True)
        save_dest = os.path.join(export_dir, "report_saved.docx")
        save_res = save_conversion_output_as(
            SaveAsRequest(
                source_output_path=out_docx,
                destination_path=save_dest,
                confirm_overwrite=False,
            ),
            _token=verify_auth_token(fetched_token),
        )
        self.assertTrue(save_res.saved)
        self.assertEqual(_sha256(save_dest), _sha256(out_docx))

    def test_14_pdf_to_docx_two_modes_cv_layout_tables_images_and_fonts(self):
        import io
        import docx
        import pymupdf as fitz

        cv_pdf = str(Path(os.path.join(self.src_dir, "synthetic_cv.pdf")).resolve())
        logo_path = self._make_png("cv_logo.png", color=(119, 112, 232, 255))

        doc = fitz.open()
        # Page 1: Title, rule, embedded logo, 2 columns, bullets, bordered table
        p1 = doc.new_page(width=595, height=842)
        p1.insert_image(fitz.Rect(460, 42, 540, 102), filename=logo_path)
        p1.insert_text((48, 64), "ALEXANDER MERCER", fontname="hebo", fontsize=20, color=(0.1, 0.1, 0.2))
        p1.insert_text((48, 86), "Principal Systems Architect  |  Seattle, WA", fontname="helv", fontsize=11)
        p1.draw_rect(fitz.Rect(48, 108, 540, 110), color=None, fill=(0.47, 0.44, 0.91))

        # Two-column section
        p1.insert_text((48, 140), "EXPERIENCE", fontname="hebo", fontsize=13)
        p1.insert_text((48, 162), "• Designed fault-tolerant storage", fontname="helv", fontsize=10.5)
        p1.insert_text((48, 180), "• Led 18-engineer platform team", fontname="helv", fontsize=10.5)
        p1.insert_text((330, 140), "CORE SKILLS", fontname="hebo", fontsize=13)
        p1.insert_text((330, 162), "Python, Rust, FastAPI", fontname="helv", fontsize=10.5)
        p1.insert_text((330, 180), "SQLite WAL, PyMuPDF", fontname="helv", fontsize=10.5)

        # Bordered table
        tbl_x0, tbl_x1, tbl_x2 = 48, 220, 540
        rows_y = [230, 254, 278]
        for ry in rows_y:
            p1.draw_line((tbl_x0, ry), (tbl_x2, ry), color=(0.2, 0.2, 0.2), width=0.8)
        for cx in (tbl_x0, tbl_x1, tbl_x2):
            p1.draw_line((cx, 230), (cx, 278), color=(0.2, 0.2, 0.2), width=0.8)
        p1.insert_text((56, 246), "Role", fontname="hebo", fontsize=10.5)
        p1.insert_text((228, 246), "Organization", fontname="hebo", fontsize=10.5)
        p1.insert_text((56, 270), "Principal Engineer", fontname="helv", fontsize=10.5)
        p1.insert_text((228, 270), "CloudCore Systems", fontname="helv", fontsize=10.5)

        # Page 2: Projects & Footer
        p2 = doc.new_page(width=595, height=842)
        p2.insert_text((48, 70), "PUBLICATIONS & EDUCATION", fontname="hebo", fontsize=14)
        p2.insert_text((48, 100), "M.S. Computer Science — University of Washington", fontname="helv", fontsize=11)
        p2.insert_text((48, 800), "Confidential CV — Page 2", fontname="helv", fontsize=9)
        doc.save(cv_pdf)
        doc.close()

        insp = inspect_files_for_conversion([cv_pdf], desktop_override=self.mock_desktop)
        docx_opt = next((o for o in insp.compatible_targets if o.target_format == "DOCX"), None)
        self.assertIsNotNone(docx_opt)
        mode_ids = [m.id for m in docx_opt.mode_options]
        self.assertEqual(mode_ids, ["editable", "preserve_appearance"])
        self.assertTrue(len(insp.document_warnings) > 0)  # Helvetica/hebo -> Arial mapping warning

        # Mode A: Editable Word Document
        j_edit = start_conversion_job(
            file_paths=[cv_pdf],
            target_format="DOCX",
            destination_dir=self.out_dir,
            conversion_mode="editable",
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_edit = _wait_job(j_edit.job_id, self.db_path)
        self.assertEqual(done_edit.status, "COMPLETED")
        self.assertEqual(done_edit.conversion_mode, "editable")
        edit_docx_path = done_edit.items[0].output_path
        self.assertTrue(len(done_edit.warnings) > 0)

        wd_edit = docx.Document(edit_docx_path)
        all_paras = [p.text for p in wd_edit.paragraphs]
        for tbl in wd_edit.tables:
            for r in tbl.rows:
                all_paras.extend(c.text for c in r.cells)
        combined_text = "\n".join(all_paras)

        self.assertNotIn("Extracted text from", combined_text)
        self.assertIn("ALEXANDER MERCER", combined_text)
        self.assertIn("Principal Engineer", combined_text)
        self.assertIn("CloudCore Systems", combined_text)
        self.assertIn("PUBLICATIONS & EDUCATION", combined_text)
        self.assertGreaterEqual(len(wd_edit.tables), 1)
        # Phase 5: the layout engine positions pictures on the page (floating wp:anchor) instead
        # of inline, so count both kinds of picture.
        body_xml = wd_edit.element.body.xml
        self.assertGreaterEqual(len(wd_edit.inline_shapes) + body_xml.count("<wp:anchor"), 1)

        # Page dimensions preserved (~A4: 8.27 x 11.69 in)
        sec0 = wd_edit.sections[0]
        self.assertAlmostEqual(sec0.page_width.inches, 595.0 / 72.0, delta=0.15)
        self.assertAlmostEqual(sec0.page_height.inches, 842.0 / 72.0, delta=0.15)

        # Verify font normalization cleaned Base14 PostScript tokens to Windows Arial
        font_names_seen = {
            r.font.name
            for p in wd_edit.paragraphs
            for r in p.runs
            if r.font and r.font.name
        }
        self.assertNotIn("Helvetica", font_names_seen)
        self.assertNotIn("hebo", font_names_seen)

        # Mode B: Preserve Original Appearance
        j_vis = start_conversion_job(
            file_paths=[cv_pdf],
            target_format="DOCX",
            destination_dir=self.out_dir,
            conversion_mode="preserve_appearance",
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_vis = _wait_job(j_vis.job_id, self.db_path)
        self.assertEqual(done_vis.status, "COMPLETED")
        self.assertEqual(done_vis.conversion_mode, "preserve_appearance")
        self.assertTrue(any("cannot be edited" in w.lower() for w in done_vis.warnings))

        vis_docx_path = done_vis.items[0].output_path
        wd_vis = docx.Document(vis_docx_path)
        self.assertEqual(len(wd_vis.sections), 2)
        self.assertEqual(len(wd_vis.inline_shapes), 2)
        self.assertAlmostEqual(wd_vis.sections[0].page_width.inches, 595.0 / 72.0, delta=0.05)
        self.assertAlmostEqual(wd_vis.sections[1].page_height.inches, 842.0 / 72.0, delta=0.05)

        # Verify real binary serving for docx-preview and Save As copy
        res_file = read_conversion_output_file(path=edit_docx_path, download=False)
        self.assertEqual(
            res_file.media_type,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        export_dir = str(self.base / "CVExport")
        os.makedirs(export_dir, exist_ok=True)
        save_copy = os.path.join(export_dir, "cv_editable_copy.docx")
        saved = save_converted_file_as(edit_docx_path, destination_path=save_copy)
        self.assertTrue(saved.saved)
        self.assertEqual(_sha256(save_copy), _sha256(edit_docx_path))

    def test_15_scanned_pdf_detection_and_safe_docx_handling(self):
        import docx
        import pymupdf as fitz

        scan_img = self._make_png("scan_page.png", color=(240, 240, 240, 255))
        scan_pdf = str(Path(os.path.join(self.src_dir, "scanned_invoice.pdf")).resolve())
        doc = fitz.open()
        pg = doc.new_page(width=612, height=792)
        pg.insert_image(fitz.Rect(0, 0, 612, 792), filename=scan_img)
        doc.save(scan_pdf)
        doc.close()

        insp = inspect_files_for_conversion([scan_pdf], desktop_override=self.mock_desktop)
        self.assertEqual(insp.valid_count, 1)
        self.assertTrue(any("scanned" in w.lower() for w in insp.document_warnings))

        j_scan = start_conversion_job(
            file_paths=[scan_pdf],
            target_format="DOCX",
            destination_dir=self.out_dir,
            conversion_mode="editable",
            desktop_override=self.mock_desktop,
            db_path=self.db_path,
        )
        done_scan = _wait_job(j_scan.job_id, self.db_path)
        self.assertEqual(done_scan.status, "COMPLETED")
        self.assertTrue(any("scanned" in w.lower() for w in done_scan.warnings))

        wd_scan = docx.Document(done_scan.items[0].output_path)
        self.assertGreaterEqual(len(wd_scan.inline_shapes), 1)
        self.assertAlmostEqual(wd_scan.sections[0].page_width.inches, 612.0 / 72.0, delta=0.05)

    def test_16_cors_preflight_5173_5174_folder_picker_scan_and_converter(self):
        import main
        from organizer.router import ScanRequest, scan_directory, select_folder_dialog
        from conversion.conversion_routes import inspect_conversion_selection, read_conversion_capabilities
        from conversion.conversion_schemas import InspectConversionRequest

        def _asgi_preflight(path: str, origin: str, req_method: str = "POST", req_headers: str = "content-type,x-taskpilot-token"):
            msgs = []
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "OPTIONS",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [
                    (b"host", b"127.0.0.1:8000"),
                    (b"origin", origin.encode()),
                    (b"access-control-request-method", req_method.encode()),
                    (b"access-control-request-headers", req_headers.encode()),
                ],
                "client": ("127.0.0.1", 50000),
                "server": ("127.0.0.1", 8000),
            }

            async def receive():
                return {"type": "http.disconnect"}

            async def send(msg):
                msgs.append(msg)

            coro = main.app(scope, receive, send)
            try:
                while True:
                    coro.send(None)
            except StopIteration:
                pass
            start = next(m for m in msgs if m["type"] == "http.response.start")
            hdrs = {k.decode().lower(): v.decode() for k, v in start["headers"]}
            return start["status"], hdrs

        # Verify local Vite origins on 5173 and 5174 succeed for organizer & converter preflights
        for origin in (
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
        ):
            for path in ("/organizer/select-folder", "/organizer/scan", "/organizer/execute", "/conversion/jobs", "/conversion/save-as"):
                st, hdrs = _asgi_preflight(path, origin)
                self.assertEqual(st, 200, f"Preflight {path} from {origin} returned {st}")
                self.assertEqual(hdrs.get("access-control-allow-origin"), origin)
                self.assertIn("X-TaskPilot-Token", hdrs.get("access-control-allow-headers", ""))
                self.assertIn("Content-Type", hdrs.get("access-control-allow-headers", ""))

        # Verify external origin is still strictly rejected (400 Bad Request, no allow-origin header)
        bad_st, bad_hdrs = _asgi_preflight("/organizer/select-folder", "http://evil.example")
        self.assertEqual(bad_st, 400)
        self.assertIsNone(bad_hdrs.get("access-control-allow-origin"))

        # Verify /health, folder selection, read-only scan, and converter connectivity
        self.assertEqual(main.health_check(), {"status": "healthy"})

        with patch("organizer.router.pick_folder_native", return_value=(True, self.src_dir, "Selected")):
            sel = select_folder_dialog()
        self.assertTrue(sel.selected)
        self.assertEqual(Path(sel.folder_path).resolve(), Path(self.src_dir).resolve())

        png_sample = self._make_png("cors_scan_item.png")
        scan_res = scan_directory(
            ScanRequest(
                folder_path=self.src_dir,
                include_subfolders=False,
                detect_duplicates=True,
                generate_plan=True,
            )
        )
        self.assertGreaterEqual(len(scan_res.files), 1)
        self.assertGreaterEqual(scan_res.summary.total_files, 1)

        caps = read_conversion_capabilities()
        self.assertTrue(caps.python_libraries.get("pillow"))
        insp = inspect_conversion_selection(InspectConversionRequest(file_paths=[png_sample]))
        self.assertEqual(insp.valid_count, 1)


if __name__ == "__main__":
    unittest.main()
