"""
Phase 5: PDF -> Word conversion quality.

Synthetic PDFs generated into temporary folders cover the layouts the converter must handle
(letter, two columns, ruled table, image-heavy page, scanned page, word-per-span text without
space glyphs, mixed page sizes, rotated text). Each conversion is checked against the PDF:
text completeness, reading order, structure, page size and the evidence-based grade.

The real regression CV (regression-input/, read-only, never committed) is used when present:
it is copied into a temporary folder before conversion and its checksum is verified unchanged.
OCR is not exercised when Tesseract is missing: that path is asserted to be reported honestly
as image-based, never as converted text.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

import docx
import docx.shared
import pymupdf

from conversion import pdf_docx_quality as quality
from conversion.conversion_service import (
    _clean_pdf_font_family,
    _convert_pdf_single,
    _find_tesseract_binary,
    _norm_key,
    _resolve_pdf_font_name,
    owned_output_locations,
)
from conversion.pdf_docx_layout import (
    _patch_pdf2docx_spaces,
    analyze_pdf,
    build_layout_docx,
    build_pdf2docx_docx,
    choose_strategy,
    pdf_font_family,
)

BACKEND_DIR = Path(__file__).resolve().parent
REGRESSION_DIR = Path(os.environ.get("TASKPILOT_REGRESSION_DIR") or (BACKEND_DIR.parent / "regression-input"))

LOREM = ("Reliable document conversion depends on reading the structure of each page before any text is "
         "written. Paragraphs wrap across several lines, headings stand apart, and columns must keep their "
         "own reading order so the text still makes sense when it is edited later on. ")


# ── Synthetic PDFs ─────────────────────────────────────────────────────────────────────


def make_letter(path: str) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=612, height=792)
    p.insert_text((72, 80), "Northwind Supplies", fontname="hebo", fontsize=16)
    p.insert_text((72, 100), "12 Harbour Road, Port Town", fontname="helv", fontsize=10)
    p.insert_text((72, 140), "Dear Customer,", fontname="helv", fontsize=11)
    y = 160
    for _ in range(3):
        rc = p.insert_textbox(pymupdf.Rect(72, y, 540, y + 130), LOREM * 2, fontname="tiro", fontsize=11,
                              align=pymupdf.TEXT_ALIGN_JUSTIFY)
        assert rc >= 0, "text box too small"
        y += 140
    p.insert_text((72, y + 20), "Kind regards,", fontname="helv", fontsize=11)
    p.insert_text((72, y + 40), "Operations Team", fontname="hebo", fontsize=11)
    doc.save(path)
    doc.close()


def make_two_column(path: str) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((50, 70), "Field Notes on Layout Analysis", fontname="hebo", fontsize=18)
    p.insert_textbox(pymupdf.Rect(50, 100, 285, 600), "Left column begins here. " + LOREM * 3 + "Left column ends here.",
                     fontname="helv", fontsize=10)
    p.insert_textbox(pymupdf.Rect(310, 100, 545, 600), "Right column begins here. " + LOREM * 3 + "Right column ends here.",
                     fontname="helv", fontsize=10)
    doc.save(path)
    doc.close()


TABLE_DATA = [["Item", "Q1", "Q2", "Q3"], ["Bolts", "120", "135", "150"], ["Nuts", "300", "280", "310"],
              ["Washers", "75", "90", "88"]]


def make_ruled_table(path: str) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((50, 60), "Quarterly Inventory", fontname="hebo", fontsize=14)
    xs, ys = [50, 200, 330, 460, 545], [80, 104, 128, 152, 176]
    for y in ys:
        p.draw_line((xs[0], y), (xs[-1], y), width=0.7)
    for x in xs:
        p.draw_line((x, ys[0]), (x, ys[-1]), width=0.7)
    for r, row in enumerate(TABLE_DATA):
        for c, val in enumerate(row):
            p.insert_text((xs[c] + 6, ys[r] + 16), val, fontname="hebo" if r == 0 else "helv", fontsize=10)
    p.insert_text((50, 210), "Totals are reviewed at the end of every quarter.", fontname="helv", fontsize=10)
    doc.save(path)
    doc.close()


def make_image_heavy(path: str) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 300), 0)
    pix.clear_with(90)
    p.insert_image(pymupdf.Rect(60, 60, 535, 420), pixmap=pix)
    p.insert_text((60, 445), "Figure 1: Warehouse floor plan overview", fontname="helv", fontsize=10)
    p.insert_image(pymupdf.Rect(60, 470, 290, 640), pixmap=pix)
    p.insert_image(pymupdf.Rect(305, 470, 535, 640), pixmap=pix)
    p.insert_text((60, 665), "Figure 2 and Figure 3: Loading bays", fontname="helv", fontsize=10)
    doc.save(path)
    doc.close()


def make_scanned(path: str) -> None:
    src = pymupdf.open()
    sp = src.new_page(width=595, height=842)
    sp.insert_text((72, 100), "This page was scanned on an office copier", fontsize=14)
    pix = sp.get_pixmap(dpi=100)
    src.close()
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_image(p.rect, pixmap=pix)
    doc.save(path)
    doc.close()


WORD_LINES = ["Developed a student enrollment portal with secure login",
              "Improved report generation time for every department",
              "Maintained clear documentation and automated tests"]


def make_word_per_span(path: str) -> None:
    """Every word drawn on its own with no space glyphs, like the exporter of the regression CV."""
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    font = pymupdf.Font("helv")
    y = 90
    for line in WORD_LINES:
        x = 60.0
        for word in line.split():
            p.insert_text((x, y), word, fontname="helv", fontsize=10)
            x += font.text_length(word, fontsize=10) + 4.2
        y += 16
    doc.save(path)
    doc.close()


def make_mixed_sizes(path: str) -> None:
    doc = pymupdf.open()
    for (w, h), text in (((595, 842), "Portrait A4 page"), ((792, 612), "Landscape letter page"), ((595, 842), "Back to portrait")):
        doc.new_page(width=w, height=h).insert_text((60, 80), text, fontsize=12)
    doc.save(path)
    doc.close()


def make_rotated(path: str) -> None:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    for i in range(8):
        p.insert_text((100 + i * 40, 700), f"Rotated label number {i}", fontsize=11, rotate=90)
    p.insert_text((60, 60), "Axis", fontsize=9)
    doc.save(path)
    doc.close()


def docx_text(path: str) -> str:
    return " ".join(quality.read_docx_facts(path).tokens)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tp_p5_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = self.tmp / "out"
        self.out.mkdir()

    def pdf(self, maker, name: str) -> str:
        path = str(self.tmp / f"{name}.pdf")
        maker(path)
        return path

    def convert(self, src: str, mode: str = "editable") -> Tuple[str, List[str], List[str], Dict[str, Any]]:
        warnings: List[str] = []
        outputs: List[str] = []
        report: Dict[str, Any] = {}
        path = _convert_pdf_single(src, "DOCX", str(self.out), set(), conversion_mode=mode,
                                   warnings_out=warnings, outputs_out=outputs, report_out=report)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(Path(path).resolve().is_relative_to(self.out.resolve()))
        return path, warnings, outputs, report

    def strategy(self, src: str) -> Tuple[str, Dict[str, Any]]:
        doc = pymupdf.open(src)
        try:
            analysis = analyze_pdf(doc)
        finally:
            doc.close()
        return choose_strategy(analysis)[0], analysis.summary()


# ── Font names ─────────────────────────────────────────────────────────────────────────


class FontNameTests(unittest.TestCase):
    def test_postscript_names_without_separator(self) -> None:
        self.assertEqual(_clean_pdf_font_family("ABCDEF+ArialMT"), "Arial")
        self.assertEqual(_clean_pdf_font_family("TimesNewRomanPSMT"), "TimesNewRoman")
        self.assertEqual(_clean_pdf_font_family("Arial-BoldMT"), "Arial")
        self.assertEqual(_clean_pdf_font_family("Calibri-Bold"), "Calibri")
        self.assertEqual(pdf_font_family("TimesNewRomanPSMT")[0], "Times New Roman")
        self.assertEqual(pdf_font_family("ABCDEF+Arial-BoldMT"), ("Arial", True, False))

    def test_installed_postscript_font_is_not_reported_missing(self) -> None:
        for raw in ("ArialMT", "ABCDEF+TimesNewRomanPSMT"):
            _name, warn = _resolve_pdf_font_name(raw, {"arial", "times new roman"})
            self.assertIsNone(warn, raw)

    def test_missing_font_notice_does_not_name_one_platform(self) -> None:
        _name, warn = _resolve_pdf_font_name("ZyxwFancySans-Bold", {"arial"})
        self.assertIn("not installed on this computer", warn)
        self.assertNotIn("Windows", warn)

    def test_linux_fonts_come_from_fontconfig(self) -> None:
        # Simulated platform (no Linux machine was used): fc-list output is parsed.
        class Out:
            stdout = "DejaVu Sans,DejaVu Sans Condensed\nLiberation Serif\n"

        quality._reset_font_cache_for_tests()
        try:
            with patch.object(quality.sys, "platform", "linux"), patch.object(quality.subprocess, "run", return_value=Out()):
                fonts = quality.installed_font_families()
            self.assertIn("dejavusans", fonts)
            self.assertIn("liberationserif", fonts)
        finally:
            quality._reset_font_cache_for_tests()

    def test_macos_without_fontconfig_reads_the_font_folders(self) -> None:
        # Simulated platform (no Mac was used): fc-list is missing, so font files are read.
        quality._reset_font_cache_for_tests()
        try:
            with patch.object(quality.sys, "platform", "darwin"), \
                    patch.object(quality.subprocess, "run", side_effect=OSError("fc-list not found")), \
                    patch.object(quality, "_font_dir_names", return_value={"Helvetica Neue", "Arial"}):
                fonts = quality.installed_font_families()
            self.assertEqual(fonts, {"helveticaneue", "arial"})
        finally:
            quality._reset_font_cache_for_tests()

    def test_family_normalization(self) -> None:
        self.assertEqual(quality.normalize_family("Times New Roman Bold"), "timesnewroman")
        self.assertEqual(quality.normalize_family("Arial (TrueType)"), "arial")
        self.assertEqual(quality.normalize_family("TimesNewRoman"), "timesnewroman")


# ── Synthetic layouts ──────────────────────────────────────────────────────────────────


class SyntheticLayoutTests(TempDirCase):
    def assert_good(self, report: Dict[str, Any]) -> Dict[str, Any]:
        q = report["quality"]
        self.assertIn(q["grade"], ("high", "good"), json.dumps(q["checks"], indent=1))
        self.assertGreaterEqual(q["text_coverage"], 0.99)
        self.assertGreaterEqual(q["reading_order"], 0.95)
        self.assertEqual(report.get("extra_outputs"), [])  # no exact-layout copy needed
        return q

    def test_letter_keeps_paragraphs_editable(self) -> None:
        src = self.pdf(make_letter, "letter")
        self.assertEqual(self.strategy(src)[0], "layout")
        path, warnings, outputs, report = self.convert(src)
        q = self.assert_good(report)
        self.assertEqual(q["engine"], "layout")
        self.assertEqual(outputs, [path])
        d = docx.Document(path)
        self.assertEqual(len(d.tables), 0)
        self.assertEqual(len(d.sections), 1)
        self.assertAlmostEqual(d.sections[0].page_width.pt, 612, delta=1)
        self.assertAlmostEqual(d.sections[0].page_height.pt, 792, delta=1)
        pdf = pymupdf.open(src)
        try:
            lines = sum(len(b.get("lines", [])) for b in pdf[0].get_text("dict")["blocks"])
        finally:
            pdf.close()
        texts = [p.text for p in d.paragraphs if p.text.strip()]
        self.assertLess(len(texts), lines - 10)  # wrapped lines were merged into paragraphs
        self.assertTrue(any(p.text.count("Reliable document conversion") >= 2 for p in d.paragraphs))
        self.assertTrue(any(w.startswith("Quality check: High fidelity") or w.startswith("Quality check: Good")
                            for w in warnings))

    def test_two_columns_keep_column_reading_order(self) -> None:
        src = self.pdf(make_two_column, "columns")
        strategy, summary = self.strategy(src)
        self.assertEqual(strategy, "layout")
        self.assertEqual(summary["column_bands"], 1)
        path, _w, _o, report = self.convert(src)
        self.assert_good(report)
        text = docx_text(path)
        self.assertLess(text.index("left column ends here"), text.index("right column begins here"))
        self.assertEqual(len(docx.Document(path).tables), 1)

    def test_ruled_table_becomes_a_word_table_in_place(self) -> None:
        src = self.pdf(make_ruled_table, "table")
        self.assertEqual(self.strategy(src)[1]["ruled_tables"], 1)
        path, _w, _o, report = self.convert(src)
        self.assert_good(report)
        d = docx.Document(path)
        self.assertEqual(len(d.tables), 1)
        cells = [[c.text.strip() for c in row.cells] for row in d.tables[0].rows]
        self.assertEqual(cells, TABLE_DATA)
        text = docx_text(path)
        self.assertLess(text.index("quarterly inventory"), text.index("washers"))
        self.assertLess(text.index("washers"), text.index("totals are reviewed"))  # table stays between them

    def test_image_heavy_page_keeps_every_picture(self) -> None:
        src = self.pdf(make_image_heavy, "images")
        path, warnings, _o, report = self.convert(src)
        q = self.assert_good(report)
        self.assertEqual(q["checks"]["pictures"]["value"], 3)
        self.assertIn("figure 1 warehouse floor plan overview", docx_text(path))
        self.assertTrue(any("placed as pictures" in w for w in warnings))

    def test_word_per_span_pdf_keeps_word_spaces_in_both_engines(self) -> None:
        src = self.pdf(make_word_per_span, "spans")
        path, _w, _o, report = self.convert(src)
        self.assert_good(report)
        self.assertEqual(report["quality"]["checks"]["word_boundaries"]["value"], 0)
        for line in WORD_LINES:
            self.assertIn(line.lower(), docx_text(path))
        # The fallback engine (pdf2docx with the whitespace-span repair) keeps the spaces too.
        alt = str(self.tmp / "pdf2docx.docx")
        build_pdf2docx_docx(src, alt)
        for line in WORD_LINES:
            self.assertIn(line.lower(), docx_text(alt))
        r = quality.assess_docx(src, alt, engine="pdf2docx", strategy="layout")
        self.assertEqual(r["checks"]["word_boundaries"]["value"], 0)

    def test_mixed_page_sizes_get_one_section_per_size(self) -> None:
        src = self.pdf(make_mixed_sizes, "mixed")
        path, _w, _o, report = self.convert(src)
        self.assert_good(report)
        sizes = [(round(s.page_width.pt), round(s.page_height.pt)) for s in docx.Document(path).sections]
        self.assertEqual(sizes, [(595, 842), (792, 612), (595, 842)])
        self.assertEqual(report["quality"]["estimated_docx_pages"], 3)

    def test_rotated_text_uses_the_fallback_engine(self) -> None:
        src = self.pdf(make_rotated, "rotated")
        strategy, summary = self.strategy(src)
        self.assertEqual(strategy, "pdf2docx")
        self.assertIn("rotated_text", summary["unsupported"])
        path, _w, _o, report = self.convert(src)
        self.assertEqual(report["quality"]["engine"], "pdf2docx")
        self.assertGreaterEqual(report["quality"]["text_coverage"], 0.95)
        self.assertIn("rotated label number 7", docx_text(path))

    def test_scanned_pdf_without_ocr_is_reported_as_image_based(self) -> None:
        if _find_tesseract_binary():
            self.skipTest("Tesseract is installed here; this test covers the OCR-unavailable path")
        src = self.pdf(make_scanned, "scan")
        self.assertEqual(self.strategy(src)[0], "scanned")
        path, warnings, outputs, report = self.convert(src)
        q = report["quality"]
        self.assertEqual(q["grade"], "image_based")
        self.assertIn("not editable", q["label"])
        self.assertTrue(any("OCR (Tesseract) is not installed" in w and "not editable" in w for w in warnings))
        self.assertFalse(any(w.startswith("Quality check: High") for w in warnings))
        d = docx.Document(path)
        self.assertEqual(len(d.inline_shapes), 1)
        self.assertEqual(quality.read_docx_facts(path).tokens, [])
        self.assertEqual(outputs, [path])  # already image-based: no second copy

    def test_preserve_appearance_is_labelled_image_based(self) -> None:
        src = self.pdf(make_letter, "visual")
        path, warnings, outputs, report = self.convert(src, mode="preserve_appearance")
        self.assertEqual(report["quality"]["grade"], "image_based")
        self.assertTrue(any("cannot be edited" in w.lower() for w in warnings))
        self.assertEqual(outputs, [path])

    def test_original_pdf_is_not_modified(self) -> None:
        src = self.pdf(make_ruled_table, "keep")
        before = sha256(Path(src))
        self.convert(src)
        self.assertEqual(sha256(Path(src)), before)
        leftovers = [p.name for p in self.out.iterdir() if p.suffix.lower() != ".docx"]
        self.assertEqual(leftovers, [])  # no temporary files left next to the output

    def test_twenty_page_document_converts_in_reasonable_time(self) -> None:
        src = str(self.tmp / "long.pdf")
        doc = pymupdf.open()
        for i in range(20):
            p = doc.new_page(width=595, height=842)
            p.insert_text((60, 60), f"Chapter {i + 1}", fontname="hebo", fontsize=16)
            p.insert_textbox(pymupdf.Rect(60, 80, 535, 780), LOREM * 9, fontname="helv", fontsize=10)
        doc.save(src)
        doc.close()
        started = time.monotonic()
        _path, _w, _o, report = self.convert(src)
        self.assertLess(time.monotonic() - started, 90)
        self.assertIn(report["quality"]["grade"], ("high", "good"))
        self.assertEqual(report["quality"]["pdf_pages"], 20)


# ── Grading ────────────────────────────────────────────────────────────────────────────


class QualityGradingTests(TempDirCase):
    def write_docx(self, name: str, paragraphs: List[str], table_rows: List[List[str]] = ()) -> str:
        d = docx.Document()
        d.sections[0].page_width = docx.shared.Pt(595)  # the synthetic PDFs are A4
        d.sections[0].page_height = docx.shared.Pt(842)
        for text in paragraphs:
            d.add_paragraph(text)
        if table_rows:
            t = d.add_table(rows=len(table_rows), cols=len(table_rows[0]))
            for r, row in enumerate(table_rows):
                for c, val in enumerate(row):
                    t.cell(r, c).text = val
        path = str(self.tmp / name)
        d.save(path)
        return path

    def test_complete_text_in_order_grades_well(self) -> None:
        src = self.pdf(make_word_per_span, "good")
        path = self.write_docx("ok.docx", WORD_LINES)
        r = quality.assess_docx(src, path, engine="test", strategy="layout", estimated_pages=1)
        self.assertIn(r["grade"], ("high", "good"))
        self.assertNotIn("perfect", json.dumps(r).lower())
        self.assertNotIn("identical", json.dumps(r).lower())

    def test_missing_and_reordered_text_grades_poor(self) -> None:
        src = self.pdf(make_letter, "lost")
        path = self.write_docx("lost.docx", ["Operations Team", "Kind regards,", "Northwind Supplies"])
        r = quality.assess_docx(src, path, engine="test", strategy="layout", estimated_pages=1)
        self.assertEqual(r["grade"], "poor")
        self.assertEqual(r["checks"]["text_completeness"]["level"], 3)

    def test_joined_words_are_detected(self) -> None:
        src = self.pdf(make_word_per_span, "joined")
        path = self.write_docx("joined.docx", [line.replace(" ", "") for line in WORD_LINES])
        r = quality.assess_docx(src, path, engine="test", strategy="layout", estimated_pages=1)
        self.assertGreaterEqual(r["checks"]["word_boundaries"]["level"], 2)
        self.assertEqual(r["grade"], "poor")

    def test_text_forced_into_tables_and_duplicated_is_flagged(self) -> None:
        src = self.pdf(make_word_per_span, "tables")
        rows = [[line, line] for line in WORD_LINES]  # every line twice, inside an invented table
        path = self.write_docx("tables.docx", [], rows)
        r = quality.assess_docx(src, path, engine="test", strategy="layout")
        self.assertGreaterEqual(r["checks"]["tables"]["level"], 2)
        self.assertGreaterEqual(r["checks"]["duplicated_content"]["level"], 2)
        self.assertIn(r["grade"], ("needs_review", "poor"))

    def test_unknown_page_count_never_grades_high(self) -> None:
        src = self.pdf(make_word_per_span, "pages")
        path = self.write_docx("pages.docx", WORD_LINES)
        r = quality.assess_docx(src, path, engine="test", strategy="layout", estimated_pages=None)
        self.assertNotEqual(r["grade"], "high")
        over = quality.assess_docx(src, path, engine="test", strategy="layout", estimated_pages=3)
        self.assertEqual(over["checks"]["page_count"]["level"], 2)

    def test_better_prefers_grade_then_score(self) -> None:
        a = {"grade": "good", "score": 80.0}
        b = {"grade": "needs_review", "score": 95.0}
        c = {"grade": "good", "score": 90.0}
        self.assertIs(quality.better(a, b), a)
        self.assertIs(quality.better(a, c), c)

    def test_pdf2docx_space_patch_is_idempotent(self) -> None:
        _patch_pdf2docx_spaces()
        _patch_pdf2docx_spaces()
        from pdf2docx.page.RawPageFitz import RawPageFitz

        self.assertTrue(getattr(RawPageFitz._preprocess_text, "_taskpilot_space_patch", False))


# ── Exact-layout companion ─────────────────────────────────────────────────────────────


class ExactLayoutCompanionTests(TempDirCase):
    def low_grade(self):
        real = quality.assess_docx

        def fake(*args, **kwargs):
            r = real(*args, **kwargs)
            if not kwargs.get("image_based"):
                r.update(grade="needs_review", label=quality.GRADE_LABELS["needs_review"], score=60.0)
            return r

        return patch("conversion.pdf_docx_quality.assess_docx", side_effect=fake)

    def test_low_grade_adds_a_labelled_image_based_copy(self) -> None:
        src = self.pdf(make_mixed_sizes, "report")
        with self.low_grade():
            path, warnings, outputs, report = self.convert(src)
        self.assertEqual(len(outputs), 2)
        self.assertEqual(outputs[0], path)
        exact = outputs[1]
        self.assertEqual(os.path.basename(exact), "report (exact layout).docx")
        self.assertEqual(report["extra_outputs"], [{"path": exact, "kind": "exact_layout",
                                                    "label": "Exact layout copy (image-based, not editable)"}])
        self.assertEqual(sorted(report["quality"]["engines_tried"]), ["layout", "pdf2docx"])  # both tried
        d = docx.Document(exact)
        self.assertEqual(len(d.inline_shapes), 3)  # one image per page
        self.assertEqual(quality.read_docx_facts(exact).tokens, [])
        self.assertTrue(any("exact layout" in w and "cannot be edited" in w for w in warnings))
        # The editable document is still the main output, with its text.
        self.assertIn("landscape letter page", docx_text(path))

    def test_desktop_job_reports_quality_and_companion(self) -> None:
        from conversion.conversion_service import get_conversion_job_status, start_conversion_job

        src_dir = self.tmp / "src"
        src_dir.mkdir()
        desktop = self.tmp / "Desktop"
        desktop.mkdir()
        src = str(src_dir / "brochure.pdf")
        make_mixed_sizes(src)
        db = str(self.tmp / "conv.db")
        with self.low_grade():
            job = start_conversion_job(file_paths=[src], target_format="DOCX", destination_dir=str(self.out),
                                       conversion_mode="editable", desktop_override=str(desktop), db_path=db)
            deadline = time.monotonic() + 120
            while True:
                st = get_conversion_job_status(job.job_id, db_path=db)
                if st.status not in ("QUEUED", "PROCESSING") or time.monotonic() > deadline:
                    break
                time.sleep(0.1)
        self.assertEqual(st.status, "COMPLETED")
        item = st.items[0]
        self.assertEqual(item.quality["grade"], "needs_review")
        self.assertEqual(len(item.extra_outputs), 1)
        extra = item.extra_outputs[0]
        self.assertEqual(extra["kind"], "exact_layout")
        self.assertTrue(os.path.isfile(extra["path"]))
        from local_data.authz import UNSCOPED

        files, _folders = owned_output_locations(UNSCOPED, db_path=db)
        self.assertIn(_norm_key(extra["path"]), files)  # preview / Save As accept the copy
        self.assertIn(_norm_key(item.output_path), files)


# ── Real CV regression (read-only fixture) ─────────────────────────────────────────────


@unittest.skipUnless((REGRESSION_DIR / "original-cv.pdf").is_file(), "regression-input/original-cv.pdf not present")
class RealCvRegressionTests(TempDirCase):
    def test_cv_converts_with_complete_text_and_simple_structure(self) -> None:
        original = REGRESSION_DIR / "original-cv.pdf"
        before = sha256(original)
        src = self.tmp / "cv.pdf"
        shutil.copyfile(original, src)
        started = time.monotonic()
        path, warnings, outputs, report = self.convert(str(src))
        elapsed = time.monotonic() - started
        self.assertEqual(sha256(original), before)  # fixture untouched
        q = report["quality"]
        self.assertIn(q["grade"], ("high", "good"), json.dumps(q["checks"], indent=1))
        self.assertEqual(q["engine"], "layout")
        self.assertGreaterEqual(q["text_coverage"], 0.99)
        self.assertGreaterEqual(q["reading_order"], 0.95)
        self.assertEqual(q["checks"]["word_boundaries"]["value"], 0)
        self.assertEqual(q["estimated_docx_pages"], 1)
        d = docx.Document(path)
        self.assertEqual(len(d.tables), 0)  # no invented tables
        self.assertEqual(len(d.sections), 1)  # no invented column sections
        pdf = pymupdf.open(src)
        try:
            self.assertAlmostEqual(d.sections[0].page_width.pt, pdf[0].rect.width, delta=1)
            self.assertAlmostEqual(d.sections[0].page_height.pt, pdf[0].rect.height, delta=1)
        finally:
            pdf.close()
        self.assertEqual(outputs, [path])
        joined = " ".join(warnings)
        self.assertNotIn("ArialMT", joined)
        self.assertNotIn("PSMT", joined)
        self.assertNotIn("Courier", joined)
        self.assertNotIn("Symbol", joined)
        self.assertLess(elapsed, 30)

    def test_previous_output_is_graded_poor(self) -> None:
        old = REGRESSION_DIR / "generated-cv.docx"
        if not old.is_file():
            self.skipTest("regression-input/generated-cv.docx not present")
        before = sha256(old)
        src = self.tmp / "cv.pdf"
        shutil.copyfile(REGRESSION_DIR / "original-cv.pdf", src)
        copy = self.tmp / "old.docx"
        shutil.copyfile(old, copy)
        r = quality.assess_docx(str(src), str(copy), engine="previous", strategy="pdf2docx")
        self.assertEqual(sha256(old), before)
        self.assertEqual(r["grade"], "poor")
        self.assertGreaterEqual(r["checks"]["word_boundaries"]["level"], 2)
        self.assertGreaterEqual(r["checks"]["tables"]["level"], 2)


# ── Cloud (web) converter ──────────────────────────────────────────────────────────────

try:
    from test_converter_reliability_phase2 import ConverterPhase2Base
except Exception:  # noqa: BLE001 - cloud test dependencies missing
    ConverterPhase2Base = None  # type: ignore[assignment]

if ConverterPhase2Base is not None:

    class CloudPdfToDocxQualityTests(ConverterPhase2Base):
        def test_cloud_item_carries_quality_without_paths(self) -> None:
            tmp = Path(tempfile.mkdtemp(prefix="tp_p5_cloud_"))
            self.addCleanup(shutil.rmtree, tmp, True)
            src = tmp / "inventory.pdf"
            make_ruled_table(str(src))
            a = self.alice
            jid = self.create(a, "converter")["job_id"]
            self.upload(a, jid, "inventory.pdf", src.read_bytes())
            r = a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a),
                                 json={"target_format": "DOCX", "conversion_mode": "editable"})
            self.assertEqual(r.status_code, 200, r.text)
            job = self.job(a, jid)
            self.assertEqual(job["status"], "COMPLETED", job)
            item = job["result"]["items"][0]
            self.assertIn(item["quality"]["grade"], ("high", "good"))
            self.assertNotIn("checks", item["quality"])  # only the public summary crosses the sandbox
            self.assertEqual([o["name"] for o in job["outputs"]], ["inventory.docx"])
            self.assertTrue(any(w.startswith("Quality check:") for w in item["warnings"]))
            self.assert_no_server_path(job)


if __name__ == "__main__":
    unittest.main()
