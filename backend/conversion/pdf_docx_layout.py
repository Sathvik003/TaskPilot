"""
TaskPilot layout engine: PDF -> editable DOCX that keeps the page layout (Phase 5).

Why it exists
-------------
pdf2docx reflows a page from guessed "sections", "columns" and "stream tables". On
documents such as CVs (labels with right-aligned dates, aligned key/value rows, thin rules)
it invents columns and tables, which breaks the layout and adds pages. It also drops every
text span that contains only whitespace, which joins words when a PDF writes each word as
its own span.

What it does
------------
1. ``analyze_pdf`` reads the evidence on every page with PyMuPDF: text spans with their
   baselines, fonts and links; visual rows; tab-separated segments; real column gutters
   (validated, not guessed); ruled tables built from intersecting vector lines; horizontal
   rules; link underlines; bullet images; other graphics; rotated, invisible (OCR layer)
   and duplicated text.
2. ``choose_strategy`` picks the engine from that evidence: this layout engine for pages it
   can express faithfully, pdf2docx for structures it cannot (irregular merged table cells,
   tables inside columns, mostly rotated text, very many columns), the scanned-page route
   when there is no text.
3. ``build_layout_docx`` writes the DOCX: one section per page size with the original page
   size and margins; one paragraph per visual line or wrapped paragraph, with the original
   font, size, bold, italic, colour, underline and links; tab stops for same-line items
   (title + date); hanging indents for bullets; rules as paragraph borders; ruled tables as
   Word tables; columns as a borderless layout table; images and graphics rendered without
   their text and placed at their exact page position behind the text; vertical spacing
   computed from the PDF baselines so the page count is kept.

The text stays fully editable. The output is a faithful approximation, not a pixel copy:
Word lays out text with its own metrics, and fonts that are not installed are substituted.
"""

from __future__ import annotations

import dataclasses
import io
import re
import statistics
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Word lays out a line with "exact" line spacing so that the baseline sits at about this
# fraction of the line height (measured with Word 365 on Windows).
BASELINE_RATIO = 0.8
TWIPS = 20  # twips per point
EMU = 12700  # EMU per point
BULLET_GLYPHS = set("•●◦▪■□▫○◆◇►▶➢➤✓✔-–—*·")

# Standard PDF fonts and common PostScript names -> font family used in the DOCX.
_STANDARD_FAMILIES = {
    "helvetica": "Arial",
    "arial": "Arial",
    "arialnarrow": "Arial Narrow",
    "times": "Times New Roman",
    "timesroman": "Times New Roman",
    "timesnewroman": "Times New Roman",
    "courier": "Courier New",
    "couriernew": "Courier New",
    "symbol": "Symbol",
    "zapfdingbats": "Segoe UI Symbol",
    "wingdings": "Wingdings",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "georgia": "Georgia",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "garamond": "Garamond",
    "bookantiqua": "Book Antiqua",
    "centurygothic": "Century Gothic",
    "segoeui": "Segoe UI",
}


def pdf_font_family(raw_name: str) -> Tuple[str, bool, bool]:
    """PDF font name -> (family, bold, italic).

    'ABCDEF+Arial-BoldMT' -> ('Arial', True, False); 'TimesNewRomanPSMT' -> ('Times New
    Roman', False, False); 'Calibri,Italic' -> ('Calibri', False, True)."""
    name = re.sub(r"^[A-Z]{6}\+", "", str(raw_name or "")).strip()
    lower = name.lower()
    bold = bool(re.search(r"bold|black|heavy|semibold|demi", lower))
    italic = bool(re.search(r"italic|oblique|-it$|inclined", lower))
    base = re.split(r"[-,]", name, maxsplit=1)[0]
    base = re.sub(r"(?:PSMT|PS|MT)$", "", base)
    stripped = re.sub(r"(?:BoldItalic|BoldOblique|Bold|Italic|Oblique|Regular)$", "", base)
    base = stripped or base
    key = re.sub(r"[^a-z]", "", base.lower())
    if key in _STANDARD_FAMILIES:
        return _STANDARD_FAMILIES[key], bold, italic
    family = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()
    return (family or "Arial"), bold, italic


# Advance width of the space character, as a fraction of the font size.
_SPACE_EM = {
    "Arial": 0.278, "Arial Narrow": 0.228, "Helvetica": 0.278, "Calibri": 0.226, "Cambria": 0.22,
    "Times New Roman": 0.25, "Georgia": 0.241, "Verdana": 0.352, "Tahoma": 0.313, "Courier New": 0.6,
    "Segoe UI": 0.274, "Garamond": 0.25, "Book Antiqua": 0.25, "Century Gothic": 0.277,
}


def natural_space(family: str, size: float) -> float:
    return _SPACE_EM.get(family, 0.27) * size


def _letter_spacing(chars: List[dict]) -> float:
    """Median gap between consecutive glyph boxes of a span: the PDF's character spacing."""
    gaps = []
    for a, b in zip(chars, chars[1:]):
        if a.get("c", " ").strip() and b.get("c", " ").strip():
            gaps.append(float(b["bbox"][0]) - float(a["bbox"][2]))
    if len(gaps) < 2:
        return 0.0
    g = statistics.median(gaps)
    return g if abs(g) >= 0.04 else 0.0


# ── Evidence model ──────────────────────────────────────────────────────────────────────


@dataclass
class Span:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    baseline: float
    size: float
    family: str
    bold: bool
    italic: bool
    color: int
    link: Optional[str] = None
    underline: bool = False
    spacing: float = 0.0  # extra space after each character (PDF Tc / wide word gaps), points

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def style_key(self) -> tuple:
        return (self.family, round(self.size * 2), self.bold, self.italic, self.color, self.underline, self.link,
                round(self.spacing * TWIPS))


@dataclass
class Segment:
    spans: List[Span]

    @property
    def x0(self) -> float:
        return min(s.x0 for s in self.spans)

    @property
    def x1(self) -> float:
        return max(s.x1 for s in self.spans)

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)


@dataclass
class Row:
    segments: List[Segment]
    baseline: float
    top: float
    bottom: float
    size: float
    bullet_x: Optional[float] = None  # an image/vector bullet in front of the row
    bullet_size: float = 0.0  # its height in points

    @property
    def x0(self) -> float:
        return min(s.x0 for s in self.segments)

    @property
    def x1(self) -> float:
        return max(s.x1 for s in self.segments)

    @property
    def text(self) -> str:
        return "\t".join(s.text for s in self.segments)

    @property
    def chars(self) -> int:
        return sum(len(s.text.strip()) for s in self.segments)


@dataclass
class Rule:
    x0: float
    x1: float
    y: float
    width: float
    color: Tuple[float, float, float]


@dataclass
class Graphic:
    rect: Tuple[float, float, float, float]
    kind: str  # image | vector | rotated_text | background


@dataclass
class TableCell:
    r: int
    c: int
    rowspan: int
    colspan: int
    rect: Tuple[float, float, float, float]
    borders: Dict[str, Optional[Rule]]
    fill: Optional[Tuple[float, float, float]] = None
    spans: List[Span] = field(default_factory=list)


@dataclass
class RuledTable:
    rect: Tuple[float, float, float, float]
    xs: List[float]
    ys: List[float]
    cells: List[TableCell]
    regular: bool


@dataclass
class Band:
    kind: str  # flow | columns | table
    top: float
    bottom: float
    rows: List[Row] = field(default_factory=list)
    columns: List[Tuple[float, float]] = field(default_factory=list)  # x ranges for kind == columns
    table: Optional[RuledTable] = None


@dataclass
class PageLayout:
    index: int
    width: float
    height: float
    spans: List[Span]
    rows: List[Row]
    bands: List[Band]
    rules: List[Rule]
    graphics: List[Graphic]
    tables: List[RuledTable]
    text_chars: int
    rotated_chars: int
    invisible_chars: int
    duplicate_spans: int
    image_coverage: float
    is_scanned: bool
    is_ocr_layer: bool
    unsupported: List[str]


@dataclass
class DocumentAnalysis:
    pages: List[PageLayout]

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def summary(self) -> Dict[str, Any]:
        return {
            "pages": self.page_count,
            "text_chars": sum(p.text_chars for p in self.pages),
            "scanned_pages": [p.index + 1 for p in self.pages if p.is_scanned],
            "ocr_layer_pages": [p.index + 1 for p in self.pages if p.is_ocr_layer],
            "column_bands": sum(1 for p in self.pages for b in p.bands if b.kind == "columns"),
            "ruled_tables": sum(len(p.tables) for p in self.pages),
            "irregular_tables": sum(1 for p in self.pages for t in p.tables if not t.regular),
            "rules": sum(len(p.rules) for p in self.pages),
            "graphics": sum(len(p.graphics) for p in self.pages),
            "rotated_chars": sum(p.rotated_chars for p in self.pages),
            "duplicate_spans": sum(p.duplicate_spans for p in self.pages),
            "unsupported": sorted({u for p in self.pages for u in p.unsupported}),
        }


# ── Analysis ────────────────────────────────────────────────────────────────────────────


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _rect_area(r: Sequence[float]) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _invisible_boxes(page) -> List[Tuple[float, float, float, float]]:
    try:
        return [tuple(t["bbox"]) for t in page.get_texttrace() if t.get("type") == 3]
    except Exception:  # noqa: BLE001 - upstream decoding issues: treat all text as visible
        return []


def _extract_spans(page) -> Tuple[List[Span], int, int, int, List[Tuple[float, float, float, float]]]:
    """Visible horizontal text spans; counts of rotated and invisible characters; rects of
    rotated text (kept as graphics)."""
    import pymupdf

    flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
    data = page.get_text("rawdict", flags=flags)
    invisible = _invisible_boxes(page)
    spans: List[Span] = []
    rotated_chars = invisible_chars = 0
    rotated_rects: List[Tuple[float, float, float, float]] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            horizontal = abs(dy) < 0.02 and dx > 0
            for raw in line.get("spans", []):
                chars = [c for c in raw.get("chars", []) if not re.match(r"[\x00-\x08\x0b-\x1f\x7f]", c.get("c", ""))]
                text = "".join(c.get("c", "") for c in chars)
                if not text:
                    continue
                bbox = raw.get("bbox") or (0, 0, 0, 0)
                if not horizontal:
                    rotated_chars += len(text.strip())
                    rotated_rects.append(tuple(bbox))
                    continue
                if invisible and any(_overlap(bbox[0], bbox[2], b[0], b[2]) > 0.5 * (bbox[2] - bbox[0])
                                     and _overlap(bbox[1], bbox[3], b[1], b[3]) > 0 for b in invisible):
                    invisible_chars += len(text.strip())
                family, name_bold, name_italic = pdf_font_family(raw.get("font", ""))
                fl = int(raw.get("flags", 0))
                origin = raw.get("origin") or (bbox[0], bbox[3])
                size = float(raw.get("size", 10.0)) or 10.0
                bold = name_bold or bool(fl & 16)
                italic = name_italic or bool(fl & 2)
                if text.strip():
                    spacing = _letter_spacing(chars)
                else:
                    # A space wider than the font's own space (wide word gaps): keep the width.
                    spacing = ((bbox[2] - bbox[0]) - natural_space(family, size) * len(text)) / max(1, len(text))
                spans.append(Span(
                    text=text, x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3], baseline=float(origin[1]),
                    size=size, family=family,
                    bold=bold, italic=italic,
                    color=int(raw.get("color", 0)) & 0xFFFFFF, spacing=max(-2.0, min(20.0, spacing)),
                ))
    return spans, rotated_chars, invisible_chars, len(spans), rotated_rects


def _dedupe_spans(spans: List[Span]) -> Tuple[List[Span], int]:
    """Drops text drawn twice at (almost) the same place, which some PDFs use for fake bold
    or shadows; the kept copy becomes bold when the copies were offset."""
    kept: List[Span] = []
    dropped = 0
    by_text: Dict[str, List[Span]] = {}
    for s in spans:
        key = s.text.strip()
        if key:
            twins = by_text.setdefault(key, [])
            dup = next((t for t in twins if abs(t.x0 - s.x0) < 1.5 and abs(t.baseline - s.baseline) < 1.5
                        and abs(t.size - s.size) < 0.5), None)
            if dup is not None:
                if abs(dup.x0 - s.x0) > 0.05 or abs(dup.baseline - s.baseline) > 0.05:
                    dup.bold = True
                dropped += 1
                continue
            twins.append(s)
        kept.append(s)
    return kept, dropped


def _classify_drawings(page, spans: List[Span]):
    """Vector paths -> horizontal rules, vertical rules, link underlines (marked on the
    spans), filled rectangles (possible cell shading) and other graphics."""
    hrules: List[Rule] = []
    vrules: List[Rule] = []
    fills: List[Tuple[Tuple[float, float, float, float], Tuple[float, float, float]]] = []
    others: List[Tuple[float, float, float, float]] = []
    bullets: List[Tuple[float, float, float, float]] = []
    page_area = max(1.0, page.rect.width * page.rect.height)
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        drawings = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
        w, h = x1 - x0, y1 - y0
        stroke = d.get("color")
        fill = d.get("fill")
        lw = float(d.get("width") or 0.0) if stroke is not None else 0.0
        items = d.get("items") or []
        # Stroked rectangles contribute four edges (cell borders drawn as boxes).
        if stroke is not None and fill is None and len(items) == 1 and items[0][0] == "re" and w > 6 and h > 6:
            col = tuple(stroke)
            hrules += [Rule(x0, x1, y0, lw or 0.5, col), Rule(x0, x1, y1, lw or 0.5, col)]
            vrules += [Rule(y0, y1, x0, lw or 0.5, col), Rule(y0, y1, x1, lw or 0.5, col)]
            continue
        color = tuple(stroke if stroke is not None else (fill or (0, 0, 0)))
        thickness = max(h, lw) if h <= 3 else h
        if h <= 3.0 and w >= 4.0:  # horizontal line or thin bar
            y = (y0 + y1) / 2
            under = [s for s in spans if s.text.strip() and -1.0 <= y - s.baseline <= 3.5
                     and _overlap(s.x0, s.x1, x0, x1) >= 0.6 * min(w, s.x1 - s.x0)]
            covered = sum(_overlap(s.x0, s.x1, x0, x1) for s in under)
            if under and covered >= 0.7 * w:
                for s in under:
                    s.underline = True
                continue
            hrules.append(Rule(x0, x1, y, max(0.25, thickness), color))
            continue
        if w <= 3.0 and h >= 4.0:
            vrules.append(Rule(y0, y1, (x0 + x1) / 2, max(0.25, max(w, lw)), color))
            continue
        if fill is not None and stroke is None and len(items) == 1 and items[0][0] == "re":
            if w * h >= 0.9 * page_area and min(fill) >= 0.97:
                continue  # white page background
            fills.append(((x0, y0, x1, y1), tuple(fill)))
            continue
        if w <= 8 and h <= 8 and fill is not None:
            bullets.append((x0, y0, x1, y1))
            continue
        others.append((x0, y0, x1, y1))
    return hrules, vrules, fills, others, bullets


def _cluster(values: List[float], tol: float) -> List[float]:
    out: List[float] = []
    for v in sorted(values):
        if out and v - out[-1] <= tol:
            continue
        out.append(v)
    return out


def _covered(rules: List[Rule], pos: float, a: float, b: float, tol: float = 2.0) -> Optional[Rule]:
    """A rule at `pos` (y for horizontal, x for vertical) covering at least 70 % of [a, b]."""
    span = max(0.1, b - a)
    total = 0.0
    best = None
    for r in rules:
        if abs(r.y - pos) <= tol:
            ov = _overlap(r.x0, r.x1, a, b)
            if ov > 0:
                total += ov
                best = best or r
    return best if total >= 0.7 * span else None


def _find_ruled_tables(hrules: List[Rule], vrules: List[Rule], spans: List[Span], fills) -> List[RuledTable]:
    """Grids of intersecting horizontal and vertical lines with text in at least two cells."""
    tol = 2.0
    used_v = set()
    tables: List[RuledTable] = []
    for i, v in enumerate(vrules):
        if i in used_v:
            continue
        # Grow a component of vertical rules connected through horizontal rules.
        comp_v = {i}
        comp_h = set()
        changed = True
        while changed:
            changed = False
            for hi, h in enumerate(hrules):
                if hi in comp_h:
                    continue
                if any(h.x0 - tol <= vrules[vi].y <= h.x1 + tol and vrules[vi].x0 - tol <= h.y <= vrules[vi].x1 + tol
                       for vi in comp_v):
                    comp_h.add(hi)
                    changed = True
            for vi, vv in enumerate(vrules):
                if vi in comp_v:
                    continue
                if any(hrules[hi].x0 - tol <= vv.y <= hrules[hi].x1 + tol and vv.x0 - tol <= hrules[hi].y <= vv.x1 + tol
                       for hi in comp_h):
                    comp_v.add(vi)
                    changed = True
        used_v |= comp_v
        xs = _cluster([vrules[vi].y for vi in comp_v], tol)
        ys = _cluster([hrules[hi].y for hi in comp_h], tol)
        if len(xs) < 2 or len(ys) < 2:
            continue
        hs = [hrules[hi] for hi in comp_h]
        vs = [vrules[vi] for vi in comp_v]
        rect = (xs[0], ys[0], xs[-1], ys[-1])
        if rect[2] - rect[0] < 20 or rect[3] - rect[1] < 8:
            continue
        table = _build_table(xs, ys, hs, vs, spans, fills)
        if table is not None:
            tables.append(table)
    return tables


def _build_table(xs, ys, hs, vs, spans, fills) -> Optional[RuledTable]:
    nr, nc = len(ys) - 1, len(xs) - 1
    # Merge neighbouring grid cells when no line separates them.
    owner = [[None] * nc for _ in range(nr)]
    cells: List[TableCell] = []
    regular = True
    for r in range(nr):
        for c in range(nc):
            if owner[r][c] is not None:
                continue
            cs = 1
            while c + cs < nc and _covered(vs, xs[c + cs], ys[r], ys[r + 1]) is None:
                cs += 1
            rs = 1
            while r + rs < nr and all(_covered(hs, ys[r + rs], xs[k], xs[k + 1]) is None for k in range(c, c + cs)):
                rs += 1
            # The merged block must be a clean rectangle (no line crossing it).
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    if owner[rr][cc] is not None:
                        regular = False
            idx = len(cells)
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    owner[rr][cc] = idx
            rect = (xs[c], ys[r], xs[c + cs], ys[r + rs])
            borders = {
                "top": _covered(hs, rect[1], rect[0], rect[2]),
                "bottom": _covered(hs, rect[3], rect[0], rect[2]),
                "left": _covered(vs, rect[0], rect[1], rect[3]),
                "right": _covered(vs, rect[2], rect[1], rect[3]),
            }
            fill = None
            for frect, fcol in fills:
                if abs(frect[0] - rect[0]) <= 2.5 and abs(frect[2] - rect[2]) <= 2.5 and abs(frect[1] - rect[1]) <= 2.5 \
                        and abs(frect[3] - rect[3]) <= 2.5 and min(fcol) < 0.99:
                    fill = fcol
            cells.append(TableCell(r, c, rs, cs, rect, borders, fill))
    # Interior lines that stop inside a merged block make the grid irregular.
    for cell in cells:
        x0, y0, x1, y1 = cell.rect
        for v in vs:
            if x0 + 2 < v.y < x1 - 2 and _overlap(v.x0, v.x1, y0, y1) > 3:
                regular = False
    filled = 0
    for s in spans:
        for cell in cells:
            x0, y0, x1, y1 = cell.rect
            if x0 - 1 <= s.cx <= x1 + 1 and y0 - 1 <= s.cy <= y1 + 1:
                cell.spans.append(s)
                break
    filled = sum(1 for cell in cells if any(sp.text.strip() for sp in cell.spans))
    if filled < 2 or len(cells) < 2:
        return None
    return RuledTable(rect=(xs[0], ys[0], xs[-1], ys[-1]), xs=list(xs), ys=list(ys), cells=cells, regular=regular)


def _build_rows(spans: List[Span]) -> List[Row]:
    """Groups spans into visual rows (shared baseline) and splits rows into segments at
    gaps far wider than a word space (tab-separated items such as a title and its date)."""
    rows: List[List[Span]] = []
    for s in sorted(spans, key=lambda sp: (sp.baseline, sp.x0)):
        target = None
        for cand in reversed(rows[-6:]):
            ref = cand[0]
            if abs(cand[-1].baseline - s.baseline) <= 0.3 * max(ref.size, s.size) and \
                    _overlap(min(c.y0 for c in cand), max(c.y1 for c in cand), s.y0, s.y1) > 0:
                target = cand
                break
        if target is None:
            rows.append([s])
        else:
            target.append(s)
    out: List[Row] = []
    for group in rows:
        group.sort(key=lambda sp: sp.x0)
        visible = [s for s in group if s.text.strip()]
        if not visible:
            continue
        size = statistics.median([s.size for s in visible])
        segments: List[List[Span]] = []
        last_ink: Optional[Span] = None
        for s in group:
            if not s.text.strip():
                if segments:
                    segments[-1].append(s)
                continue
            if last_ink is not None:
                gap = s.x0 - last_ink.x1
                if gap > max(1.8 * size, 12.0):
                    segments.append([s])
                    last_ink = s
                    continue
                # Separate words that the PDF positioned without a space character.
                seg = segments[-1]
                joined = "".join(x.text for x in seg)
                if gap >= 0.15 * size and not joined.endswith((" ", "\t")) and not s.text.startswith(" "):
                    extra = gap - natural_space(last_ink.family, last_ink.size)
                    seg.append(Span(" ", last_ink.x1, s.y0, s.x0, s.y1, s.baseline, last_ink.size, last_ink.family,
                                    last_ink.bold, last_ink.italic, last_ink.color, last_ink.link if last_ink.link == s.link else None,
                                    False, max(-1.0, min(20.0, extra))))
                seg.append(s)
            else:
                segments.append([s])
            last_ink = s
        segs = []
        for seg in segments:
            while seg and not seg[-1].text.strip():
                seg.pop()
            if seg:
                seg[0] = _lstrip_span(seg[0])
                seg[-1] = _rstrip_span(seg[-1])
                segs.append(Segment(seg))
        if not segs:
            continue
        out.append(Row(segments=segs, baseline=statistics.median([s.baseline for s in visible]),
                       top=min(s.y0 for s in visible), bottom=max(s.y1 for s in visible), size=size))
    out.sort(key=lambda r: r.baseline)
    return out


def _lstrip_span(s: Span) -> Span:
    t = s.text.lstrip()
    return s if t == s.text else dataclasses.replace(s, text=t)


def _rstrip_span(s: Span) -> Span:
    t = s.text.rstrip()
    return s if t == s.text else dataclasses.replace(s, text=t)


def _subtract(free: List[Tuple[float, float]], occ: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    out = free
    for a, b in occ:
        nxt = []
        for f0, f1 in out:
            if b <= f0 or a >= f1:
                nxt.append((f0, f1))
                continue
            if a > f0:
                nxt.append((f0, a))
            if b < f1:
                nxt.append((b, f1))
        out = nxt
    return out


def _first_word_width(seg: Segment) -> float:
    text = seg.text.strip()
    if not text:
        return 0.0
    word = text.split()[0]
    return (seg.x1 - seg.x0) * len(word) / max(1, len(text))


def _wrapped_run(rows: List[Row], col: Tuple[float, float]) -> bool:
    """Running paragraph text in the column: three consecutive lines with the same size and
    left edge where each line break is a real wrap (the next line's first word would not
    have fitted on the line before)."""
    lines: List[Tuple[Row, Segment]] = []
    for row in rows:
        segs = [s for s in row.segments if s.x0 >= col[0] - 1 and s.x1 <= col[1] + 1]
        if len(segs) == 1:
            lines.append((row, segs[0]))
        else:
            lines.append((row, None))  # type: ignore[arg-type]
    col_right = max((s.x1 for _, s in lines if s is not None), default=col[1])
    chain = 1
    for (ra, a), (rb, b) in zip(lines, lines[1:]):
        ok = (a is not None and b is not None and abs(a.x0 - b.x0) <= 2.0 and abs(ra.size - rb.size) <= 0.6
              and 0.9 * ra.size <= rb.baseline - ra.baseline <= 1.75 * ra.size
              and a.x1 + _first_word_width(b) + 0.25 * ra.size >= col_right - 3.0)
        chain = chain + 1 if ok else 1
        if chain >= 3:
            return True
    return False


def _find_bands(rows: List[Row], left: float, right: float) -> List[Band]:
    """Splits the page into full-width flow bands and true column bands.

    A column band is a run of rows with an empty vertical gutter that is not just a set of
    aligned pairs (label + date): the columns must either be independent (rows rarely share
    a baseline across the gutter) or both contain running, wrapped text."""
    width = max(1.0, right - left)
    bands: List[Band] = []
    flow: List[Row] = []
    i, n = 0, len(rows)

    def flush_flow():
        if flow:
            bands.append(Band("flow", flow[0].top, flow[-1].bottom, rows=list(flow)))
            flow.clear()

    while i < n:
        free = [(left - 1, right + 1)]
        j = i
        inner: List[Tuple[float, float]] = []
        while j < n:
            occ = [(s.x0 - 1.5, s.x1 + 1.5) for s in rows[j].segments]
            nxt = _subtract(free, occ)
            cand = [iv for iv in nxt if iv[1] - iv[0] >= 9 and iv[0] > left + 0.08 * width and iv[1] < right - 0.08 * width]
            if not cand:
                break
            free, inner = nxt, cand
            j += 1
        block = rows[i:j]
        if len(block) >= 4 and inner and len(inner) <= 3:
            gutters = sorted(inner)
            edges = [left] + [g for iv in gutters for g in iv] + [right]
            cols = [(edges[k], edges[k + 1]) for k in range(0, len(edges), 2)]
            per_col_rows = [[r for r in block if any(c0 - 1 <= s.x0 and s.x1 <= c1 + 1 for s in r.segments)] for c0, c1 in cols]
            chars = [sum(len(s.text.strip()) for r in block for s in r.segments if c0 - 1 <= s.x0 and s.x1 <= c1 + 1)
                     for c0, c1 in cols]
            total = max(1, sum(chars))
            shared = sum(1 for r in block if sum(1 for c0, c1 in cols
                                                if any(c0 - 1 <= s.x0 and s.x1 <= c1 + 1 for s in r.segments)) >= 2)
            right_rows = sum(len(pr) for pr in per_col_rows[1:])
            aligned_ratio = shared / max(1, min(len(pr) for pr in per_col_rows) or 1)
            substantial = all(len(pr) >= 3 for pr in per_col_rows) and all(c >= 0.12 * total for c in chars)
            independent = aligned_ratio < 0.5
            running = all(_wrapped_run(block, col) for col in cols)
            if substantial and right_rows and (independent or running):
                flush_flow()
                bands.append(Band("columns", min(r.top for r in block), max(r.bottom for r in block),
                                  rows=list(block), columns=cols))
                i = j
                continue
        flow.append(rows[i])
        i += 1
    flush_flow()
    return bands


def _attach_bullets(rows: List[Row], bullet_rects: List[Tuple[float, float, float, float]]) -> List[Tuple[float, float, float, float]]:
    """Tiny images or shapes just left of a row's text become that row's bullet."""
    unused = []
    for b in bullet_rects:
        bx0, by0, bx1, by1 = b
        cy = (by0 + by1) / 2
        target = None
        for row in rows:
            first = row.segments[0]
            if row.top - 2 <= cy <= row.bottom + 2 and 0 <= first.x0 - bx1 <= 3 * row.size and row.bullet_x is None:
                target = row
                break
        if target is None:
            unused.append(b)
        else:
            target.bullet_x = bx0
            target.bullet_size = by1 - by0
    return unused


def _analyze_page(page, index: int) -> PageLayout:
    width, height = float(page.rect.width), float(page.rect.height)
    spans, rotated_chars, invisible_chars, _, rotated_rects = _extract_spans(page)
    spans, duplicates = _dedupe_spans(spans)
    text_chars = sum(len(s.text.strip()) for s in spans)
    # Links: a span whose centre lies in a URI link rectangle carries the link.
    try:
        links = [(l["from"], l.get("uri")) for l in page.get_links() if l.get("uri")]
    except Exception:  # noqa: BLE001
        links = []
    for s in spans:
        for rect, uri in links:
            if rect.x0 - 1 <= s.cx <= rect.x1 + 1 and rect.y0 - 1 <= s.cy <= rect.y1 + 1 and s.text.strip():
                s.link = uri
                break
    hrules, vrules, fills, others, vec_bullets = _classify_drawings(page, spans)
    # Images: tiny ones next to text are bullets, the rest are graphics.
    images: List[Tuple[float, float, float, float]] = []
    img_bullets: List[Tuple[float, float, float, float]] = []
    page_area = max(1.0, width * height)
    covered_area = 0.0
    try:
        infos = page.get_image_info()
    except Exception:  # noqa: BLE001
        infos = []
    for info in infos:
        x0, y0, x1, y1 = info["bbox"]
        x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(width, x1), min(height, y1)
        if x1 - x0 <= 0.5 or y1 - y0 <= 0.5:
            continue
        covered_area += (x1 - x0) * (y1 - y0)
        if (x1 - x0) <= 10 and (y1 - y0) <= 10:
            img_bullets.append((x0, y0, x1, y1))
        else:
            images.append((x0, y0, x1, y1))
    image_coverage = min(1.0, covered_area / page_area)
    is_scanned = text_chars < 10 and image_coverage >= 0.3
    is_ocr_layer = text_chars >= 10 and invisible_chars >= 0.6 * text_chars and image_coverage >= 0.5

    tables = _find_ruled_tables(hrules, vrules, spans, fills)
    in_table = set()
    for t in tables:
        for cell in t.cells:
            for s in cell.spans:
                in_table.add(id(s))
    flow_spans = [s for s in spans if id(s) not in in_table]
    rows = _build_rows(flow_spans)
    leftover = _attach_bullets(rows, img_bullets + vec_bullets)

    xs = [s.x0 for r in rows for s in r.segments] + [t.rect[0] for t in tables]
    xe = [s.x1 for r in rows for s in r.segments] + [t.rect[2] for t in tables]
    left = min(xs) if xs else 36.0
    right = max(xe) if xe else width - 36.0
    bands = _find_bands(rows, left, right)
    for t in tables:
        # A flow band with rows above and below the table is split there, so the table is
        # written between them (reading order) instead of after the whole flow.
        split: List[Band] = []
        for b in bands:
            if b.kind == "flow" and b.top < t.rect[1] < b.bottom:
                above = [r for r in b.rows if r.baseline <= t.rect[1]]
                below = [r for r in b.rows if r.baseline > t.rect[1]]
                for part in (above, below):
                    if part:
                        split.append(Band("flow", part[0].top, max(r.bottom for r in part), rows=part))
            else:
                split.append(b)
        bands = split
        bands.append(Band("table", t.rect[1], t.rect[3], table=t))
    bands.sort(key=lambda b: b.top)

    # Rules that belong to tables are drawn by the table; the others stay page rules.
    def in_any_table(rule: Rule, vertical: bool = False) -> bool:
        for t in tables:
            x0, y0, x1, y1 = t.rect
            if vertical:
                if x0 - 2 <= rule.y <= x1 + 2 and rule.x0 >= y0 - 2 and rule.x1 <= y1 + 2:
                    return True
            elif y0 - 2 <= rule.y <= y1 + 2 and rule.x0 >= x0 - 2 and rule.x1 <= x1 + 2:
                return True
        return False

    graphics: List[Graphic] = []
    # Long rules become paragraph borders (they move with the text); short ones are drawn.
    page_rules = []
    for r in hrules:
        if in_any_table(r):
            continue
        if r.x1 - r.x0 >= 0.5 * max(1.0, right - left):
            page_rules.append(r)
        else:
            graphics.append(Graphic((r.x0, r.y - r.width / 2 - 0.5, r.x1, r.y + r.width / 2 + 0.5), "vector"))
    for r in vrules:
        if not in_any_table(r, vertical=True):
            graphics.append(Graphic((r.y - r.width / 2 - 0.5, r.x0, r.y + r.width / 2 + 0.5, r.x1), "vector"))
    for rect in others:
        graphics.append(Graphic(rect, "vector"))
    for rect, col in fills:
        if not any(c.fill is not None and abs(c.rect[0] - rect[0]) <= 2.5 and abs(c.rect[1] - rect[1]) <= 2.5
                   for t in tables for c in t.cells):
            graphics.append(Graphic(rect, "vector"))
    for rect in images:
        if is_ocr_layer and _rect_area(rect) >= 0.5 * page_area:
            continue  # the scanned page image under an OCR text layer: the text replaces it
        graphics.append(Graphic(rect, "image"))
    for rect in leftover:
        graphics.append(Graphic(rect, "vector"))
    for rect in rotated_rects:
        graphics.append(Graphic(tuple(rect), "rotated_text"))

    unsupported: List[str] = []
    if any(not t.regular for t in tables):
        unsupported.append("irregular_table")
    for t in tables:
        for b in bands:
            if b.kind == "columns" and _overlap(b.top, b.bottom, t.rect[1], t.rect[3]) > 4:
                unsupported.append("table_in_columns")
    if any(b.kind == "columns" and len(b.columns) > 4 for b in bands):
        unsupported.append("many_columns")
    if rotated_chars > 0.25 * max(1, text_chars + rotated_chars) and rotated_chars > 40:
        unsupported.append("rotated_text")
    return PageLayout(
        index=index, width=width, height=height, spans=spans, rows=rows, bands=bands, rules=page_rules,
        graphics=graphics, tables=tables, text_chars=text_chars, rotated_chars=rotated_chars,
        invisible_chars=invisible_chars, duplicate_spans=duplicates, image_coverage=image_coverage,
        is_scanned=is_scanned, is_ocr_layer=is_ocr_layer, unsupported=sorted(set(unsupported)),
    )


def analyze_pdf(doc) -> DocumentAnalysis:
    """Evidence for every page of an open PyMuPDF document."""
    return DocumentAnalysis(pages=[_analyze_page(doc.load_page(i), i) for i in range(doc.page_count)])


def choose_strategy(analysis: DocumentAnalysis) -> Tuple[str, List[str]]:
    """'scanned' | 'layout' | 'pdf2docx', with the evidence that decided it."""
    reasons: List[str] = []
    if analysis.page_count and all(p.is_scanned for p in analysis.pages):
        return "scanned", ["no extractable text on any page; pages are images"]
    unsupported = sorted({u for p in analysis.pages for u in p.unsupported})
    if unsupported:
        labels = {
            "irregular_table": "ruled tables with irregular merged cells",
            "table_in_columns": "ruled tables inside multi-column text",
            "many_columns": "more than four text columns",
            "rotated_text": "mostly rotated text",
        }
        return "pdf2docx", [f"structure the layout engine cannot express: {labels.get(u, u)}" for u in unsupported]
    s = analysis.summary()
    reasons.append(f"{s['text_chars']} characters of extractable text on {s['pages']} page(s)")
    if s["column_bands"]:
        reasons.append(f"{s['column_bands']} validated multi-column region(s)")
    if s["ruled_tables"]:
        reasons.append(f"{s['ruled_tables']} ruled table(s) with a regular grid")
    if s["rules"]:
        reasons.append(f"{s['rules']} horizontal rule(s)")
    if s["scanned_pages"]:
        reasons.append(f"scanned page(s) {s['scanned_pages']} kept as images")
    return "layout", reasons


# ── DOCX writer ─────────────────────────────────────────────────────────────────────────


def _hex(color: int) -> str:
    return f"{color & 0xFFFFFF:06X}"


def _rgb_hex(col: Sequence[float]) -> str:
    vals = [max(0, min(255, int(round(float(c) * 255)))) for c in (list(col) + [0, 0, 0])[:3]]
    return "".join(f"{v:02X}" for v in vals)


class _Writer:
    """Builds the DOCX with python-docx plus direct WordprocessingML where python-docx has
    no API (tabs, borders, exact spacing, floating pictures, hyperlinks, table grids)."""

    def __init__(self, analysis: DocumentAnalysis, graphics_png: Dict[int, List[Tuple[Tuple[float, float, float, float], bytes]]]):
        import docx
        from docx.oxml.ns import qn

        self.qn = qn
        self.analysis = analysis
        self.graphics_png = graphics_png
        self.doc = docx.Document()
        self.body = self.doc.element.body
        for p in list(self.body):
            if p.tag == qn("w:p"):
                self.body.remove(p)
        self.estimated_overflow_pages = 0
        self.fonts_used: Dict[str, int] = {}
        self._pic_id = 1000

    # -- low level XML helpers ------------------------------------------------------
    def el(self, tag: str, **attrs):
        from docx.oxml import OxmlElement

        e = OxmlElement(tag)
        for k, v in attrs.items():
            e.set(self.qn(k.replace("_", ":", 1)), str(v))
        return e

    def new_paragraph(self, container):
        p = self.el("w:p")
        if container is self.body:
            sect = self.body.find(self.qn("w:sectPr"))
            if sect is not None:
                sect.addprevious(p)
            else:
                self.body.append(p)
        else:
            container.append(p)
        return p

    def ppr(self, p, *, before: float, line: float, left: float = 0.0, right: float = 0.0, first: float = 0.0,
            align: str = "left", tabs: Sequence[Tuple[str, float]] = (), page_break: bool = False,
            border: Optional[Tuple[str, Rule]] = None):
        ppr = self.el("w:pPr")
        if page_break:
            ppr.append(self.el("w:pageBreakBefore"))
        ppr.append(self.el("w:widowControl", w_val="0"))
        if border is not None:
            side, rule = border
            bdr = self.el("w:pBdr")
            bdr.append(self.el(f"w:{side}", w_val="single", w_sz=str(max(2, min(96, int(round(rule.width * 8))))),
                               w_space="0", w_color=_rgb_hex(rule.color)))
            ppr.append(bdr)
        if tabs:
            t = self.el("w:tabs")
            for kind, pos in sorted(tabs, key=lambda x: x[1]):
                t.append(self.el("w:tab", w_val=kind, w_pos=str(max(0, int(round(pos * TWIPS))))))
            ppr.append(t)
        ppr.append(self.el("w:spacing", w_before=str(max(0, int(round(before * TWIPS)))), w_after="0",
                           w_line=str(max(20, int(round(line * TWIPS)))), w_lineRule="exact"))
        ind = self.el("w:ind", w_left=str(int(round(left * TWIPS))), w_right=str(int(round(right * TWIPS))))
        if first < 0:
            ind.set(self.qn("w:hanging"), str(int(round(-first * TWIPS))))
        elif first > 0:
            ind.set(self.qn("w:firstLine"), str(int(round(first * TWIPS))))
        ppr.append(ind)
        ppr.append(self.el("w:jc", w_val={"left": "left", "center": "center", "right": "right", "justify": "both"}[align]))
        p.append(ppr)
        return ppr

    def run(self, parent, text: str, span: Optional[Span], *, size: Optional[float] = None):
        r = self.el("w:r")
        rpr = self.el("w:rPr")
        family = span.family if span else "Arial"
        rpr.append(self.el("w:rFonts", w_ascii=family, w_hAnsi=family, w_cs=family, w_eastAsia=family))
        if span and span.bold:
            rpr.append(self.el("w:b"))
            rpr.append(self.el("w:bCs"))
        if span and span.italic:
            rpr.append(self.el("w:i"))
            rpr.append(self.el("w:iCs"))
        if span and span.color:
            rpr.append(self.el("w:color", w_val=_hex(span.color)))
        if span and abs(span.spacing) * TWIPS >= 1:
            rpr.append(self.el("w:spacing", w_val=str(int(round(span.spacing * TWIPS)))))
        sz = size if size is not None else (span.size if span else 10.0)
        half = str(max(2, int(round(sz * 2))))
        rpr.append(self.el("w:sz", w_val=half))
        rpr.append(self.el("w:szCs", w_val=half))
        if span and span.underline:
            rpr.append(self.el("w:u", w_val="single"))
        r.append(rpr)
        parts = text.split("\t")
        for k, part in enumerate(parts):
            if k:
                r.append(self.el("w:tab"))
            if part:
                t = self.el("w:t")
                t.text = part
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                r.append(t)
        parent.append(r)
        if span and text.strip():
            self.fonts_used[family] = self.fonts_used.get(family, 0) + len(text.strip())
        return r

    def hyperlink(self, p, uri: str):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT

        try:
            rid = self.doc.part.relate_to(uri, RT.HYPERLINK, is_external=True)
        except Exception:  # noqa: BLE001 - an unusable link target: keep the text only
            return p
        h = self.el("w:hyperlink")
        h.set(self.qn("r:id"), rid)
        p.append(h)
        return h

    def write_spans(self, p, spans: Sequence[Span]):
        """Runs grouped by identical formatting; linked spans inside w:hyperlink."""
        group: List[Span] = []

        def flush():
            if not group:
                return
            text = "".join(s.text for s in group)
            ink = next((s for s in group if s.text.strip()), group[0])
            parent = self.hyperlink(p, ink.link) if ink.link else p
            self.run(parent, text, ink)
            group.clear()

        for s in spans:
            if group and s.text.strip() and s.style_key() != next((g for g in group if g.text.strip()), group[0]).style_key():
                flush()
            group.append(s)
        flush()

    # -- floating pictures ----------------------------------------------------------
    def floating_picture(self, p, png: bytes, rect: Tuple[float, float, float, float]):
        from docx.oxml import parse_xml
        from docx.oxml.shape import CT_Inline

        x0, y0, x1, y1 = rect
        r_el = self.el("w:r")
        p.append(r_el)
        rid, _image = self.doc.part.get_or_add_image(io.BytesIO(png))
        cx, cy = max(1, int(round((x1 - x0) * EMU))), max(1, int(round((y1 - y0) * EMU)))
        self._pic_id += 1
        inline = CT_Inline.new_pic_inline(self._pic_id, rid, f"graphic{self._pic_id}.png", cx, cy)
        anchor_xml = (
            '<wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            f'distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{self._pic_id}" behindDoc="1" '
            'locked="0" layoutInCell="0" allowOverlap="1">'
            '<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="page"><wp:posOffset>{int(round(x0 * EMU))}</wp:posOffset></wp:positionH>'
            f'<wp:positionV relativeFrom="page"><wp:posOffset>{int(round(y0 * EMU))}</wp:posOffset></wp:positionV>'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
            '</wp:anchor>'
        )
        anchor = parse_xml(anchor_xml)
        for child in list(inline):
            if child.tag.endswith("}extent"):
                continue
            anchor.append(child)
        drawing = self.el("w:drawing")
        drawing.append(anchor)
        r_el.append(drawing)

    # -- layout -----------------------------------------------------------------------
    def build(self):
        from docx.enum.section import WD_SECTION

        pages = self.analysis.pages
        groups: List[List[PageLayout]] = []
        for pg in pages:
            if groups and abs(groups[-1][0].width - pg.width) < 1 and abs(groups[-1][0].height - pg.height) < 1:
                groups[-1].append(pg)
            else:
                groups.append([pg])
        for gi, group in enumerate(groups):
            margins = self._margins(group)
            if gi == 0:
                section = self.doc.sections[0]
            else:
                section = self.doc.add_section(WD_SECTION.NEW_PAGE)
            from docx.shared import Pt

            section.page_width = Pt(group[0].width)
            section.page_height = Pt(group[0].height)
            section.left_margin, section.right_margin = Pt(margins[0]), Pt(margins[2])
            section.top_margin, section.bottom_margin = Pt(margins[1]), Pt(margins[3])
            section.header_distance = Pt(0)
            section.footer_distance = Pt(0)
            for pg in group:
                # A new section already starts a new page; later pages of a group break explicitly.
                self._write_page(pg, margins, page_break=pg is not group[0])
        # Word needs a paragraph after a final table.
        last = [c for c in self.body if c.tag != self.qn("w:sectPr")]
        if last and last[-1].tag == self.qn("w:tbl"):
            p = self.new_paragraph(self.body)
            self.ppr(p, before=0, line=1)
        return self.doc

    def _margins(self, group: List[PageLayout]) -> Tuple[float, float, float, float]:
        lefts, rights, tops, bottoms = [], [], [], []
        for pg in group:
            xs = [s.x0 for r in pg.rows for s in r.segments] + [t.rect[0] for t in pg.tables]
            xe = [s.x1 for r in pg.rows for s in r.segments] + [t.rect[2] for t in pg.tables]
            ys = [r.top for r in pg.rows] + [t.rect[1] for t in pg.tables]
            ye = [r.bottom for r in pg.rows] + [t.rect[3] for t in pg.tables]
            if xs:
                lefts.append(min(xs))
                rights.append(pg.width - max(xe))
                tops.append(min(ys))
                bottoms.append(pg.height - max(ye))
        w = group[0].width
        left = min(lefts) if lefts else 36.0
        right = min(rights) if rights else 36.0
        left = max(0.0, min(left, w / 3))
        right = max(0.0, min(right, w / 3))
        top = max(0.0, min(min(tops) - 1.0 if tops else 36.0, 72.0))
        bottom = max(0.0, min((min(bottoms) - 2.0) if bottoms else 28.0, 28.0))
        return left, top, right, bottom

    def _rule_paragraph(self, container, rule: Rule, cursor: float, left: float, right: float,
                        page_break: bool) -> Tuple[Any, float]:
        """An empty 1 pt paragraph whose bottom border is the rule, at the rule's position."""
        p = self.new_paragraph(container)
        top_y = rule.y - rule.width / 2 - 1.0
        self.ppr(p, before=max(0.0, top_y - cursor), line=1.0, left=rule.x0 - left, right=right - rule.x1,
                 page_break=page_break, border=("bottom", rule))
        return p, max(cursor, top_y) + 1.0 + rule.width

    def _write_page(self, pg: PageLayout, margins, page_break: bool):
        left, top, right, bottom = margins
        content_left, content_right = left, pg.width - right
        cursor = top
        first_para = None
        need_break = page_break
        pending = sorted(pg.rules, key=lambda r: r.y)  # consumed in order, also inside flow bands
        bands = sorted(pg.bands, key=lambda b: b.top)
        if bands and bands[0].kind != "flow" and not (pending and pending[0].y < bands[0].top):
            p = self.new_paragraph(self.body)
            self.ppr(p, before=0, line=1, page_break=need_break)
            need_break = False
            first_para = p
            cursor += 1
        for band in bands:
            while pending and pending[0].y < band.top:
                p, cursor = self._rule_paragraph(self.body, pending.pop(0), cursor, content_left, content_right, need_break)
                need_break = False
                first_para = first_para if first_para is not None else p
            if band.kind == "flow":
                p0, cursor = self._write_flow(self.body, band.rows, content_left, content_right, cursor, need_break,
                                              rules=pending, rule_bounds=(content_left, content_right),
                                              rules_until=band.bottom)
                if p0 is not None:
                    need_break = False
                    first_para = first_para if first_para is not None else p0
            elif band.kind == "columns":
                cursor = self._write_columns(band, content_left, content_right, cursor)
            elif band.kind == "table" and band.table is not None:
                cursor = self._write_table(band.table, content_left, cursor)
        while pending:
            p, cursor = self._rule_paragraph(self.body, pending.pop(0), cursor, content_left, content_right, need_break)
            need_break = False
            first_para = first_para if first_para is not None else p
        if first_para is None:
            first_para = self.new_paragraph(self.body)
            self.ppr(first_para, before=0, line=1, page_break=need_break)
        for rect, png in self.graphics_png.get(pg.index, []):
            self.floating_picture(first_para, png, rect)
        if cursor > pg.height - bottom + 0.5:
            self.estimated_overflow_pages += 1

    def _paragraphs(self, rows: List[Row], right: float) -> List[List[Row]]:
        paras: List[List[Row]] = []
        for row in rows:
            if paras and self._continues(paras[-1], row, right):
                paras[-1].append(row)
            else:
                paras.append([row])
        return paras

    @staticmethod
    def _text_x(row: Row) -> float:
        segs = row.segments
        if row.bullet_x is None and len(segs) >= 2 and segs[0].text.strip() and len(segs[0].text.strip()) <= 2 \
                and segs[0].text.strip()[0] in BULLET_GLYPHS:
            return segs[1].x0
        return segs[0].x0

    def _continues(self, para: List[Row], row: Row, right: float) -> bool:
        last = para[-1]
        if len(row.segments) != 1 or row.bullet_x is not None:
            return False
        last_segs = last.segments[1:] if (last.bullet_x is None and self._text_x(last) != last.segments[0].x0) else last.segments
        if len(last_segs) != 1:
            return False
        first_text = row.segments[0].text.strip()
        if not first_text or first_text[0] in BULLET_GLYPHS and len(first_text.split()[0]) <= 2:
            return False
        if abs(row.segments[0].x0 - self._text_x(para[0])) > 2.0:
            return False
        if abs(row.size - last.size) > 0.6:
            return False
        pitch = row.baseline - last.baseline
        if not (0.9 * row.size <= pitch <= 1.75 * row.size):
            return False
        if len(para) >= 2:
            prev_pitch = para[-1].baseline - para[-2].baseline
            if abs(pitch - prev_pitch) > max(1.0, 0.12 * prev_pitch):
                return False
        # Wrap evidence: the next row's first word would not have fitted on the previous line.
        seg = row.segments[0]
        word = first_text.split()[0]
        chars = max(1, len(seg.text.strip()))
        word_w = (seg.x1 - seg.x0) * len(word) / chars
        return last.x1 + word_w + 0.25 * row.size >= right - 1.5

    def _write_flow(self, container, rows: List[Row], left: float, right: float, cursor: float,
                    page_break: bool, rules: Optional[List[Rule]] = None,
                    rule_bounds: Optional[Tuple[float, float]] = None,
                    rules_until: Optional[float] = None) -> Tuple[Any, float]:
        """Writes rows as paragraphs. `rules` (sorted, consumed in place) are emitted as rule
        paragraphs between the paragraphs they lie between, up to `rules_until`."""
        first = None
        width = right - left
        for para in self._paragraphs(rows, right):
            head = para[0]
            while rules and rule_bounds and rules[0].y < head.top:
                p, cursor = self._rule_paragraph(container, rules.pop(0), cursor, rule_bounds[0], rule_bounds[1],
                                                 page_break and first is None)
                first = first if first is not None else p
            size = max(r.size for r in para)
            if len(para) >= 2:
                line = statistics.median([b.baseline - a.baseline for a, b in zip(para, para[1:])])
            else:
                line = size * 1.15
            line = max(line, size * 1.0)
            top_y = head.baseline - BASELINE_RATIO * line
            before = top_y - cursor
            if before < 0:
                # Rows closer than a full line: shrink the line box rather than push down.
                line = max(size * 0.95, min(line, head.baseline - cursor) / BASELINE_RATIO) if head.baseline > cursor else line
                top_y = head.baseline - BASELINE_RATIO * line
                before = max(0.0, top_y - cursor)
            text_x = self._text_x(head)
            align = "left"
            tabs: List[Tuple[str, float]] = []
            ind_left = text_x - left
            first_line = 0.0
            ind_right = 0.0
            segs = head.segments
            bullet_text_seg = text_x != segs[0].x0
            if len(para) == 1 and len(segs) == 1 and head.bullet_x is None:
                seg = segs[0]
                if abs((seg.x0 + seg.x1) / 2 - (left + right) / 2) <= max(2.5, 0.01 * width) and seg.x0 > left + 12:
                    align, ind_left = "center", 0.0
                elif abs(seg.x1 - right) <= 2.5 and seg.x0 > left + 0.25 * width:
                    align, ind_left = "right", 0.0
                else:
                    ind_right = -min(12.0, max(0.0, right - seg.x1) + 6.0) if right - seg.x1 < 12 else 0.0
            elif len(para) >= 2:
                ends = [r.x1 for r in para]
                max_end = max(ends)
                if max_end < right - 6:
                    ind_right = right - (max_end + 1.5)
                if len(para) >= 3 and all(abs(e - max_end) <= 2.0 for e in ends[:-1]):
                    align = "justify"
            if head.bullet_x is not None or bullet_text_seg:
                bx = head.bullet_x if head.bullet_x is not None else segs[0].x0
                first_line = bx - text_x
                tabs.append(("left", text_x - left))
            for k, seg in enumerate(segs):
                if k == 0 or (bullet_text_seg and k == 1):
                    continue
                if abs(seg.x1 - right) <= 12.0 or (k == len(segs) - 1 and seg.x0 > left + 0.55 * width):
                    tabs.append(("right", min(seg.x1, right) - left))
                else:
                    tabs.append(("left", seg.x0 - left))
            p = self.new_paragraph(container)
            self.ppr(p, before=before, line=line, left=ind_left, right=ind_right, first=first_line, align=align,
                     tabs=tabs, page_break=page_break and first is None)
            if head.bullet_x is not None:
                ink = next((s for s in segs[0].spans if s.text.strip()), segs[0].spans[0])
                # The "•" glyph is about 0.31 em wide: size it like the original bullet picture.
                bsize = max(0.8 * ink.size, min(1.6 * ink.size, head.bullet_size / 0.31)) if head.bullet_size else ink.size
                self.run(p, "•", Span("•", 0, 0, 0, 0, 0, bsize, ink.family, False, False, 0))
                self.run(p, "\t", Span("\t", 0, 0, 0, 0, 0, ink.size, ink.family, False, False, 0))
            for ri, row in enumerate(para):
                if ri:
                    self.run(p, " ", row.segments[0].spans[0])
                for k, seg in enumerate(row.segments):
                    if k:
                        self.run(p, "\t", seg.spans[0])
                    self.write_spans(p, seg.spans)
            first = first if first is not None else p
            cursor = max(cursor, top_y) + line * len(para)
        while rules and rule_bounds and rules_until is not None and rules[0].y <= rules_until:
            p, cursor = self._rule_paragraph(container, rules.pop(0), cursor, rule_bounds[0], rule_bounds[1],
                                             page_break and first is None)
            first = first if first is not None else p
        return first, cursor

    def _cell_props(self, tc, width: float, *, borders: Optional[Dict[str, Optional[Rule]]] = None,
                    fill=None, gridspan: int = 1, vmerge: Optional[str] = None):
        tcpr = self.el("w:tcPr")
        tcpr.append(self.el("w:tcW", w_w=str(int(round(width * TWIPS))), w_type="dxa"))
        if gridspan > 1:
            tcpr.append(self.el("w:gridSpan", w_val=str(gridspan)))
        if vmerge:
            tcpr.append(self.el("w:vMerge", w_val=vmerge) if vmerge == "restart" else self.el("w:vMerge"))
        b = self.el("w:tcBorders")
        for side in ("top", "left", "bottom", "right"):
            rule = (borders or {}).get(side)
            if rule is None:
                b.append(self.el(f"w:{side}", w_val="nil"))
            else:
                b.append(self.el(f"w:{side}", w_val="single", w_sz=str(max(2, min(96, int(round(rule.width * 8))))),
                                 w_space="0", w_color=_rgb_hex(rule.color)))
        tcpr.append(b)
        if fill is not None:
            tcpr.append(self.el("w:shd", w_val="clear", w_color="auto", w_fill=_rgb_hex(fill)))
        mar = self.el("w:tcMar")
        for side in ("top", "left", "bottom", "right"):
            mar.append(self.el(f"w:{side}", w_w="0", w_type="dxa"))
        tcpr.append(mar)
        tc.append(tcpr)

    def _table(self, x_offset: float, widths: List[float]):
        tbl = self.el("w:tbl")
        tblpr = self.el("w:tblPr")
        tblpr.append(self.el("w:tblW", w_w=str(int(round(sum(widths) * TWIPS))), w_type="dxa"))
        tblpr.append(self.el("w:tblInd", w_w=str(int(round(x_offset * TWIPS))), w_type="dxa"))
        tblpr.append(self.el("w:tblLayout", w_type="fixed"))
        mar = self.el("w:tblCellMar")
        for side in ("top", "left", "bottom", "right"):
            mar.append(self.el(f"w:{side}", w_w="0", w_type="dxa"))
        tblpr.append(mar)
        tbl.append(tblpr)
        grid = self.el("w:tblGrid")
        for w in widths:
            grid.append(self.el("w:gridCol", w_w=str(int(round(w * TWIPS)))))
        tbl.append(grid)
        sect = self.body.find(self.qn("w:sectPr"))
        if sect is not None:
            sect.addprevious(tbl)
        else:
            self.body.append(tbl)
        return tbl

    def _write_columns(self, band: Band, left: float, right: float, cursor: float) -> float:
        cols = band.columns
        bounds = [left] + [(cols[k][1] + cols[k + 1][0]) / 2 for k in range(len(cols) - 1)] + [right]
        widths = [bounds[k + 1] - bounds[k] for k in range(len(cols))]
        tbl = self._table(0.0, widths)
        tr = self.el("w:tr")
        trpr = self.el("w:trPr")
        trpr.append(self.el("w:cantSplit"))
        tr.append(trpr)
        tbl.append(tr)
        bottom = cursor
        for k in range(len(cols)):
            tc = self.el("w:tc")
            self._cell_props(tc, widths[k])
            tr.append(tc)
            c0, c1 = bounds[k], bounds[k + 1]
            rows = []
            for row in band.rows:
                segs = [s for s in row.segments if c0 - 1 <= s.x0 and s.x1 <= c1 + 1]
                if segs:
                    keep = row.bullet_x is not None and c0 <= row.bullet_x <= c1
                    rows.append(Row(segs, row.baseline, row.top, row.bottom, row.size,
                                    row.bullet_x if keep else None, row.bullet_size if keep else 0.0))
            col_right = cols[k][1]
            _, end = self._write_flow(tc, rows, c0, col_right, cursor, False)
            if not len(tc.findall(self.qn("w:p"))):
                self.ppr(self.new_paragraph(tc), before=0, line=1)
            bottom = max(bottom, end)
        return bottom

    def _write_table(self, table: RuledTable, left: float, cursor: float) -> float:
        xs, ys = table.xs, table.ys
        widths = [xs[k + 1] - xs[k] for k in range(len(xs) - 1)]
        top_gap = max(0.0, ys[0] - cursor)
        if top_gap > 0.5:
            spacer = self.new_paragraph(self.body)
            self.ppr(spacer, before=max(0.0, top_gap - 1.0), line=1)
        tbl = self._table(xs[0] - left, widths)
        by_pos = {(c.r, c.c): c for c in table.cells}
        covered: Dict[Tuple[int, int], TableCell] = {}
        for c in table.cells:
            for rr in range(c.r, c.r + c.rowspan):
                for cc in range(c.c, c.c + c.colspan):
                    covered[(rr, cc)] = c
        for r in range(len(ys) - 1):
            tr = self.el("w:tr")
            trpr = self.el("w:trPr")
            trpr.append(self.el("w:trHeight", w_val=str(int(round((ys[r + 1] - ys[r]) * TWIPS))), w_hRule="atLeast"))
            tr.append(trpr)
            tbl.append(tr)
            c = 0
            while c < len(xs) - 1:
                cell = covered.get((r, c))
                if cell is None:
                    c += 1
                    continue
                tc = self.el("w:tc")
                width = xs[cell.c + cell.colspan] - xs[cell.c]
                vmerge = None
                if cell.rowspan > 1:
                    vmerge = "restart" if cell.r == r else "continue"
                self._cell_props(tc, width, borders=cell.borders, fill=cell.fill, gridspan=cell.colspan, vmerge=vmerge)
                tr.append(tc)
                if (cell.r, cell.c) == (r, c) and by_pos.get((r, c)) is cell:
                    rows = _build_rows(cell.spans)
                    x0, y0, x1, _ = cell.rect
                    self._write_flow(tc, rows, x0, x1, y0, False)
                if not len(tc.findall(self.qn("w:p"))):
                    self.ppr(self.new_paragraph(tc), before=0, line=1)
                c += cell.colspan
        return max(cursor, ys[-1])


# ── Graphics layer ──────────────────────────────────────────────────────────────────────


def _merge_rects(rects: List[Tuple[float, float, float, float]], gap: float = 3.0) -> List[Tuple[float, float, float, float]]:
    out = [list(r) for r in rects]
    changed = True
    while changed:
        changed = False
        merged: List[List[float]] = []
        for r in out:
            for m in merged:
                if r[0] <= m[2] + gap and m[0] <= r[2] + gap and r[1] <= m[3] + gap and m[1] <= r[3] + gap:
                    m[0], m[1], m[2], m[3] = min(m[0], r[0]), min(m[1], r[1]), max(m[2], r[2]), max(m[3], r[3])
                    changed = True
                    break
            else:
                merged.append(r)
        out = merged
    return [tuple(r) for r in out]


def render_graphics(doc, analysis: DocumentAnalysis, max_px: int = 2400) -> Dict[int, List[Tuple[Tuple[float, float, float, float], bytes]]]:
    """Renders every page's graphics (images, vector art, rotated text) without the text
    that the DOCX re-creates, as transparent PNG pieces with their page rectangles."""
    import pymupdf

    out: Dict[int, List[Tuple[Tuple[float, float, float, float], bytes]]] = {}
    for pg in analysis.pages:
        rects = [g.rect for g in pg.graphics]
        if not rects:
            continue
        clusters = _merge_rects([r for r in rects if r[2] - r[0] > 0.3 and r[3] - r[1] > 0.3])
        if not clusters:
            continue
        tmp = pymupdf.open()
        try:
            tmp.insert_pdf(doc, from_page=pg.index, to_page=pg.index)
            page = tmp.load_page(0)
            # Remove only the text that the DOCX re-creates (horizontal, visible text).
            for s in pg.spans:
                if s.text.strip():
                    page.add_redact_annot(pymupdf.Rect(s.x0, s.y0, s.x1, s.y1), fill=False)
            if pg.spans:
                page.apply_redactions(images=0, graphics=0, text=0)
            pieces = []
            for rect in clusters:
                clip = pymupdf.Rect(*rect) & page.rect
                if clip.is_empty or clip.width < 0.5 or clip.height < 0.5:
                    continue
                zoom = 200.0 / 72.0
                if max(clip.width, clip.height) * zoom > max_px:
                    zoom = max_px / max(clip.width, clip.height)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=True)
                pieces.append(((clip.x0, clip.y0, clip.x1, clip.y1), pix.tobytes("png")))
            if pieces:
                out[pg.index] = pieces
        finally:
            tmp.close()
    return out


def build_layout_docx(src_path: str, dest_path: str, analysis: Optional[DocumentAnalysis] = None) -> Dict[str, Any]:
    """Writes the layout-preserving DOCX; returns facts for the quality check."""
    import pymupdf

    doc = pymupdf.open(src_path)
    try:
        analysis = analysis or analyze_pdf(doc)
        graphics = render_graphics(doc, analysis)
        writer = _Writer(analysis, graphics)
        word = writer.build()
        word.save(dest_path)
        return {
            "estimated_pages": analysis.page_count + writer.estimated_overflow_pages,
            "fonts_used": dict(writer.fonts_used),
            "graphics_pieces": sum(len(v) for v in graphics.values()),
        }
    finally:
        doc.close()


# ── pdf2docx with the whitespace-span fix ───────────────────────────────────────────────

_PDF2DOCX_PATCH_LOCK = threading.Lock()
_PDF2DOCX_PATCHED = False


def _patch_pdf2docx_spaces() -> None:
    """pdf2docx drops every text span that contains only whitespace (text/Spans.py). PDFs
    that write each word as its own span (WPS, some Word exports) then lose every word
    space. Before pdf2docx builds its spans, merge whitespace-only spans into the preceding
    span of the same line, so the spaces survive."""
    global _PDF2DOCX_PATCHED
    with _PDF2DOCX_PATCH_LOCK:
        if _PDF2DOCX_PATCHED:
            return
        from pdf2docx.page import RawPageFitz as raw_module

        original = raw_module.RawPageFitz._preprocess_text

        def preprocess_text(self, **settings):
            blocks = original(self, **settings)
            for block in blocks:
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    merged = []
                    for span in line.get("spans", []):
                        text = "".join(c.get("c", "") for c in span.get("chars", []))
                        if merged and text and not text.strip():
                            merged[-1].setdefault("chars", []).extend(span.get("chars", []))
                            continue
                        merged.append(span)
                    line["spans"] = merged
            return blocks

        preprocess_text._taskpilot_space_patch = True  # type: ignore[attr-defined]
        raw_module.RawPageFitz._preprocess_text = preprocess_text
        _PDF2DOCX_PATCHED = True


def build_pdf2docx_docx(src_path: str, dest_path: str) -> Dict[str, Any]:
    _patch_pdf2docx_spaces()
    from pdf2docx import Converter

    cv = Converter(src_path)
    try:
        cv.convert(dest_path)
    finally:
        cv.close()
    return {"estimated_pages": None, "fonts_used": {}, "graphics_pieces": None}
