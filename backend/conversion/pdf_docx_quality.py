"""
Evidence-based quality assessment of a PDF -> DOCX conversion.

The checks compare what the PDF contains with what the generated DOCX contains, never just
"the file opens" or "the page count matches":

- text completeness: share of PDF words present in the DOCX (multiset), and the same at
  character level so joined or split words can be told apart from lost text;
- extra / duplicated content: DOCX words the PDF does not have, and words repeated more often
  than in the PDF (typical of false table detection);
- joined / split words: DOCX tokens equal to two consecutive PDF words glued together, and the
  reverse;
- reading order: sequence similarity between the DOCX word order and the PDF word order (the
  better of the PDF's content order and its geometric top-to-bottom order);
- layout structure: page size, sections, tables the PDF evidence does not support, share of
  text placed in table cells, missing pictures, the engine's page-count estimate;
- fonts: fonts actually used by runs that are not installed on this machine.

Every check has a level (0 pass, 1 minor, 2 major, 3 severe); the grade is decided by the
worst level. The grades describe text and structure fidelity: none of them claims an exact
visual match, and the messages say so.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
import threading
import unicodedata
import zipfile
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = "{%s}" % W_NS

GRADES = ("high", "good", "needs_review", "poor")
GRADE_LABELS = {
    "high": "High fidelity",
    "good": "Good fidelity",
    "needs_review": "Needs review",
    "poor": "Poor fidelity",
    "image_based": "Image-based (not editable)",
}
_LEVEL_GRADE = {0: "high", 1: "good", 2: "needs_review", 3: "poor"}
_ORDER_TOKEN_CAP = 12000  # reading-order comparison is quadratic: compare the first N words

# ── Installed fonts (cross-platform) ───────────────────────────────────────────────────

_FONT_LOCK = threading.Lock()
_FONT_CACHE: Optional[Set[str]] = None
_STYLE_WORDS = re.compile(
    # Not "roman", "book" or "black": they are part of family names (Times New Roman, Book
    # Antiqua, Arial Black).
    r"\s+(?:regular|bold|italic|oblique|medium|light|thin|semibold|demibold|extrabold|ultrabold|"
    r"narrow|condensed)\b.*$",
    re.IGNORECASE,
)


def normalize_family(name: str) -> str:
    """'Times New Roman Bold' / 'TimesNewRoman' / 'times new roman' -> 'timesnewroman'."""
    base = (name or "").strip()
    base = re.sub(r"\s*\((?:truetype|opentype|type 1|all res)\)\s*$", "", base, flags=re.IGNORECASE)
    base = _STYLE_WORDS.sub("", base)
    return re.sub(r"[^0-9a-z]", "", base.lower())


def _windows_font_names() -> Set[str]:
    names: Set[str] = set()
    try:
        import winreg
    except ImportError:
        return names
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                idx = 0
                while True:
                    try:
                        value_name = winreg.EnumValue(key, idx)[0]
                    except OSError:
                        break
                    idx += 1
                    for part in re.split(r"\s*&\s*|,", value_name.split("(")[0]):
                        if part.strip():
                            names.add(part.strip())
        except OSError:
            continue
    return names


def _fontconfig_names() -> Set[str]:
    names: Set[str] = set()
    try:
        out = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return names
    for line in out.stdout.splitlines():
        for part in line.split(","):
            if part.strip():
                names.add(part.strip())
    return names


def _font_dir_names(limit: int = 4000) -> Set[str]:
    """Last resort (no registry, no fontconfig, e.g. macOS): family names read from font files."""
    dirs = ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
            os.path.expanduser("~/.local/share/fonts"), "/Library/Fonts", "/System/Library/Fonts",
            "/System/Library/Fonts/Supplemental", os.path.expanduser("~/Library/Fonts")]
    names: Set[str] = set()
    seen = 0
    try:
        import pymupdf
    except ImportError:
        return names
    for base in dirs:
        if not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for fname in files:
                if not fname.lower().endswith((".ttf", ".otf", ".ttc")):
                    continue
                seen += 1
                if seen > limit:
                    return names
                try:
                    names.add(pymupdf.Font(fontfile=os.path.join(root, fname)).name)
                except Exception:  # noqa: BLE001 - unreadable font file
                    names.add(os.path.splitext(fname)[0])
    return names


def installed_font_families() -> Set[str]:
    """Normalized family names of the fonts installed on this machine (empty = unknown)."""
    global _FONT_CACHE
    with _FONT_LOCK:
        if _FONT_CACHE is None:
            raw: Set[str] = set()
            if sys.platform == "win32":
                raw |= _windows_font_names()
                windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
                if not raw and windir:
                    raw |= {os.path.splitext(f)[0] for f in os.listdir(os.path.join(windir, "Fonts"))
                            if f.lower().endswith((".ttf", ".otf", ".ttc"))} if os.path.isdir(os.path.join(windir, "Fonts")) else set()
            else:
                raw |= _fontconfig_names()
                if not raw:
                    raw |= _font_dir_names()
            _FONT_CACHE = {n for n in (normalize_family(r) for r in raw) if n}
        return set(_FONT_CACHE)


def _reset_font_cache_for_tests() -> None:
    global _FONT_CACHE
    with _FONT_LOCK:
        _FONT_CACHE = None


# ── Words ──────────────────────────────────────────────────────────────────────────────

_PUNCT_EDGE = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)
_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u00ad": ""}


def _norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    for k, v in _LIGATURES.items():
        text = text.replace(k, v)
    return text


def tokenize(text: str) -> List[str]:
    """Lower-cased words with leading/trailing punctuation removed; punctuation-only tokens
    (bullets, dashes, separators) are dropped since their presence is not text content."""
    out: List[str] = []
    for raw in _norm_text(text).split():
        tok = _PUNCT_EDGE.sub("", raw.lower())
        if tok:
            out.append(tok)
    return out


def _chars(tokens: Iterable[str]) -> Counter:
    c: Counter = Counter()
    for t in tokens:
        c.update(t)
    return c


def pdf_word_orders(doc) -> Tuple[List[str], List[str]]:
    """(content order, geometric order) token sequences of the visible PDF text."""
    content: List[str] = []
    geometric: List[str] = []
    for page in doc:
        try:
            words = page.get_text("words", sort=False)
        except Exception:  # noqa: BLE001
            continue
        for w in words:
            content.extend(tokenize(w[4]))
        rows: List[Tuple[float, float, str]] = []
        for w in words:
            h = max(1.0, w[3] - w[1])
            rows.append((round(((w[1] + w[3]) / 2) / (h * 0.6)), w[0], w[4]))
        rows.sort(key=lambda r: (r[0], r[1]))
        for _r, _x, text in rows:
            geometric.extend(tokenize(text))
    return content, geometric


class DocxFacts:
    """What the DOCX contains, read straight from its WordprocessingML."""

    def __init__(self) -> None:
        self.tokens: List[str] = []
        self.table_tokens = 0
        self.tables = 0
        self.sections = 0
        self.page_sizes: List[Tuple[float, float]] = []
        self.pictures = 0
        self.explicit_page_breaks = 0
        self.fonts: Counter = Counter()


def read_docx_facts(docx_path: str) -> DocxFacts:
    import lxml.etree as LET

    facts = DocxFacts()
    with zipfile.ZipFile(docx_path) as zf:
        root = LET.fromstring(zf.read("word/document.xml"))
        default_font = None
        try:
            styles = LET.fromstring(zf.read("word/styles.xml"))
            rf = styles.find(f"{_W}docDefaults/{_W}rPrDefault/{_W}rPr/{_W}rFonts")
            if rf is not None:
                default_font = rf.get(f"{_W}ascii") or rf.get(f"{_W}hAnsi")
        except KeyError:
            pass

    body = root.find(f"{_W}body")
    if body is None:
        return facts
    facts.tables = len(body.findall(f".//{_W}tbl"))
    sect_prs = body.findall(f".//{_W}sectPr")
    facts.sections = len(sect_prs)
    for sp in sect_prs:
        pg = sp.find(f"{_W}pgSz")
        if pg is not None and pg.get(f"{_W}w") and pg.get(f"{_W}h"):
            facts.page_sizes.append((int(pg.get(f"{_W}w")) / 20.0, int(pg.get(f"{_W}h")) / 20.0))
    facts.pictures = len(root.findall(f".//{{http://schemas.openxmlformats.org/drawingml/2006/main}}blip"))
    facts.pictures += len(root.findall(".//{urn:schemas-microsoft-com:vml}imagedata"))
    facts.explicit_page_breaks = len([b for b in root.iter(f"{_W}br") if b.get(f"{_W}type") == "page"])
    facts.explicit_page_breaks += len(root.findall(f".//{_W}pageBreakBefore"))

    for para in body.iter(f"{_W}p"):
        in_table = any(anc.tag == f"{_W}tc" for anc in para.iterancestors())
        parts: List[str] = []
        for el in para.iter(f"{_W}t", f"{_W}tab", f"{_W}br", f"{_W}cr", f"{_W}noBreakHyphen", f"{_W}sym"):
            if any(anc.tag in (f"{_W}del", f"{_W}moveFrom") for anc in el.iterancestors()):
                continue
            if el.tag == f"{_W}t":
                parts.append(el.text or "")
                run = el.getparent()
                if run is not None and run.tag == f"{_W}r" and (el.text or "").strip():
                    rf = run.find(f"{_W}rPr/{_W}rFonts")
                    name = None
                    if rf is not None:
                        name = rf.get(f"{_W}ascii") or rf.get(f"{_W}hAnsi")
                    name = name or default_font
                    if name:
                        facts.fonts[name] += len(el.text or "")
            elif el.tag == f"{_W}noBreakHyphen":
                parts.append("-")
            else:
                parts.append(" ")
        toks = tokenize("".join(parts))
        facts.tokens.extend(toks)
        if in_table:
            facts.table_tokens += len(toks)
    return facts


# ── Checks ─────────────────────────────────────────────────────────────────────────────


def _ratio(a: Sequence[str], b: Sequence[str]) -> float:
    if not a and not b:
        return 1.0
    a = list(a[:_ORDER_TOKEN_CAP])
    b = list(b[:_ORDER_TOKEN_CAP])
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _glued_count(candidates: Counter, stream: Sequence[str], cap: int = 4000) -> int:
    """How many of `candidates` (token -> count) are two or more consecutive `stream` tokens
    written without the spaces between them."""
    joined = "".join(stream)
    starts: Dict[int, int] = {}
    pos = 0
    for i, t in enumerate(stream):
        starts[pos] = i
        pos += len(t)
    starts[pos] = len(stream)
    total = 0
    for idx, (tok, n) in enumerate(candidates.items()):
        if idx >= cap or len(tok) < 2:
            continue
        at = joined.find(tok)
        while at != -1:
            end = at + len(tok)
            if at in starts and end in starts and starts[end] - starts[at] >= 2:
                total += n
                break
            at = joined.find(tok, at + 1)
    return total


def _check(level: int, value: Any, detail: str) -> Dict[str, Any]:
    return {"level": level, "value": value, "detail": detail}


def _level(value: float, minor: float, major: float, severe: Optional[float] = None, higher_is_better: bool = True) -> int:
    if higher_is_better:
        if severe is not None and value < severe:
            return 3
        return 2 if value < major else (1 if value < minor else 0)
    if severe is not None and value > severe:
        return 3
    return 2 if value > major else (1 if value > minor else 0)


def assess_docx(
    pdf_path: str,
    docx_path: str,
    *,
    engine: str,
    strategy: str,
    analysis=None,
    estimated_pages: Optional[int] = None,
    image_based: bool = False,
) -> Dict[str, Any]:
    """Compares the PDF with the DOCX and returns the quality report (JSON-serializable)."""
    import pymupdf

    from .pdf_docx_layout import analyze_pdf

    doc = pymupdf.open(pdf_path)
    try:
        if analysis is None:
            analysis = analyze_pdf(doc)
        content_order, geometric_order = pdf_word_orders(doc)
        pdf_pages = doc.page_count
        pdf_sizes = [(round(p.rect.width, 1), round(p.rect.height, 1)) for p in doc]
        # Pictures that carry content; tiny images (bullets, dots) are rebuilt as text glyphs.
        pdf_images = 0
        for p in doc:
            try:
                infos = p.get_image_info()
            except Exception:  # noqa: BLE001
                infos = []
            pdf_images += sum(1 for i in infos if (i["bbox"][2] - i["bbox"][0]) > 10 or (i["bbox"][3] - i["bbox"][1]) > 10)
    finally:
        doc.close()
    facts = read_docx_facts(docx_path)
    summary = analysis.summary()

    report: Dict[str, Any] = {
        "engine": engine,
        "strategy": strategy,
        "pdf_pages": pdf_pages,
        "estimated_docx_pages": estimated_pages,
        "checks": {},
        "warnings": [],
    }
    checks: Dict[str, Dict[str, Any]] = report["checks"]

    if image_based:
        report.update(grade="image_based", label=GRADE_LABELS["image_based"], score=None,
                      summary="Pages were placed as images: the layout looks like the PDF, but the text is not editable.")
        checks["editable_text"] = _check(2, 0, "The document contains page images, not editable text.")
        return report

    pdf_counter = Counter(content_order)
    docx_counter = Counter(facts.tokens)
    pdf_total = sum(pdf_counter.values())
    docx_total = sum(docx_counter.values())

    if pdf_total == 0:
        checks["text_completeness"] = _check(2, None, "The PDF has no extractable text to compare.")
    else:
        common = sum((pdf_counter & docx_counter).values())
        coverage = common / pdf_total
        char_pdf, char_docx = _chars(content_order), _chars(facts.tokens)
        char_cov = sum((char_pdf & char_docx).values()) / max(1, sum(char_pdf.values()))
        missing = pdf_total - common
        checks["text_completeness"] = _check(
            max(_level(coverage, 0.99, 0.95, 0.80), _level(char_cov, 0.995, 0.97, 0.85)),
            round(coverage, 4),
            f"{common} of {pdf_total} PDF words found ({missing} missing); character coverage {char_cov:.1%}.",
        )
        report["text_coverage"] = round(coverage, 4)
        report["char_coverage"] = round(char_cov, 4)

        extra = sum((docx_counter - pdf_counter).values())
        extra_ratio = extra / max(1, docx_total)
        duplicated = sum(max(0, docx_counter[t] - pdf_counter[t]) for t in pdf_counter)
        dup_ratio = duplicated / pdf_total
        checks["extra_content"] = _check(_level(extra_ratio, 0.01, 0.05, 0.25, higher_is_better=False), round(extra_ratio, 4),
                                         f"{extra} DOCX word(s) do not occur in the PDF.")
        checks["duplicated_content"] = _check(_level(dup_ratio, 0.005, 0.03, 0.2, higher_is_better=False), round(dup_ratio, 4),
                                              f"{duplicated} PDF word(s) appear more often in the DOCX than in the PDF.")

        joined = _glued_count(docx_counter - pdf_counter, content_order)  # run-together word groups
        split = _glued_count(pdf_counter - docx_counter, facts.tokens)
        js_ratio = (joined + split) / pdf_total
        checks["word_boundaries"] = _check(_level(js_ratio, 0.0001, 0.02, 0.15, higher_is_better=False), joined + split,
                                           f"{joined} run-together word group(s) and {split} split word(s).")

        order = max(_ratio(content_order, facts.tokens), _ratio(geometric_order, facts.tokens))
        checks["reading_order"] = _check(_level(order, 0.95, 0.85, 0.60), round(order, 4),
                                         f"Word-sequence similarity with the PDF reading order: {order:.1%}.")
        report["reading_order"] = round(order, 4)

    # Page size: every DOCX section size must be one of the PDF page sizes.
    if facts.page_sizes:
        bad = [s for s in facts.page_sizes
               if not any(abs(s[0] - w) <= 3 and abs(s[1] - h) <= 3 for w, h in pdf_sizes)]
        checks["page_size"] = _check(2 if bad else 0, len(bad),
                                     "Page size matches the PDF." if not bad else f"{len(bad)} section(s) have a page size the PDF does not use.")

    expected_tables = summary["ruled_tables"] + summary["column_bands"]
    allowed_sections = max(1, pdf_pages) + 2 * summary["column_bands"]
    if facts.sections > allowed_sections:
        checks["sections"] = _check(1, facts.sections,
                                    f"{facts.sections} sections for {pdf_pages} page(s): column or section breaks the PDF evidence does not support.")
    else:
        checks["sections"] = _check(0, facts.sections, f"{facts.sections} section(s).")

    unexpected_tables = max(0, facts.tables - expected_tables)
    table_share = facts.table_tokens / max(1, len(facts.tokens))
    if unexpected_tables and summary["rotated_chars"]:
        # Vertical text can only be expressed in Word as a table cell (or text box) with a
        # text direction: tables are expected there, but the layout still differs.
        checks["tables"] = _check(1, facts.tables, f"{facts.tables} table(s) hold rotated (vertical) text.")
    elif unexpected_tables and expected_tables == 0 and table_share > 0.3:
        checks["tables"] = _check(2, facts.tables,
                                  f"{table_share:.0%} of the text is inside {facts.tables} table(s) although the PDF has no ruled tables or columns.")
    elif unexpected_tables:
        checks["tables"] = _check(1, facts.tables,
                                  f"{facts.tables} table(s) for {expected_tables} table/column region(s) found in the PDF.")
    else:
        checks["tables"] = _check(0, facts.tables, f"{facts.tables} table(s), consistent with the PDF structure.")

    if pdf_images and not facts.pictures:
        checks["pictures"] = _check(1, 0, f"The PDF has {pdf_images} image(s) but the DOCX has no pictures.")
    else:
        checks["pictures"] = _check(0, facts.pictures, f"{facts.pictures} picture(s).")

    if estimated_pages is None:
        minimum = max(facts.explicit_page_breaks + 1, 1)
        checks["page_count"] = _check(1, None,
                                      f"Page count could not be estimated (at least {minimum}); compare it with the PDF's {pdf_pages} page(s).")
    else:
        over = estimated_pages - pdf_pages
        checks["page_count"] = _check(0 if over <= 0 else (1 if over == 1 else 2), estimated_pages,
                                      f"Estimated {estimated_pages} page(s) for the PDF's {pdf_pages}.")

    installed = installed_font_families()
    used = {name for name, n in facts.fonts.items() if n > 0}
    if installed:
        missing_fonts = sorted(f for f in used if normalize_family(f) not in installed)
        checks["fonts"] = _check(1 if missing_fonts else 0, missing_fonts,
                                 "All fonts used by the text are installed." if not missing_fonts
                                 else f"Not installed here: {', '.join(missing_fonts)}.")
    else:
        missing_fonts = []
        checks["fonts"] = _check(0, None, "The installed-font list is unavailable on this system.")
    report["fonts_used"] = sorted(used)
    report["missing_fonts"] = missing_fonts

    worst = max(c["level"] for c in checks.values())
    grade = _LEVEL_GRADE[worst]
    cov = report.get("text_coverage", 0.0)
    order = report.get("reading_order", 0.0)
    penalties = sum({0: 0, 1: 3, 2: 12, 3: 30}[c["level"]] for c in checks.values())
    score = max(0.0, min(100.0, 100.0 * (0.55 * cov + 0.45 * order) - penalties))
    report.update(grade=grade, label=GRADE_LABELS[grade], score=round(score, 1))
    report["summary"] = {
        "high": "Text, reading order and structure checks passed. Spacing and line breaks may still differ slightly from the PDF.",
        "good": "Text is complete and in order; some layout differences were detected.",
        "needs_review": "Some text or layout problems were detected; check the document against the PDF.",
        "poor": "Significant text or layout problems were detected.",
    }[grade]
    report["warnings"] = [c["detail"] for name, c in checks.items() if c["level"] >= 1 and name != "fonts"]
    return report


def better(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """The report with the better grade (then score)."""
    def key(r: Dict[str, Any]) -> Tuple[int, float]:
        g = r.get("grade")
        rank = len(GRADES) - GRADES.index(g) if g in GRADES else 0
        return rank, float(r.get("score") or 0.0)
    return a if key(a) >= key(b) else b
