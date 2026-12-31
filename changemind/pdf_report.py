"""Professional PDF report generator for ChangeMind AI.

Standard library only: the PDF is written by hand (Type 1 Helvetica family,
FlateDecode content streams, a proper cross-reference table) so the report
feature adds no third-party dependency.

Public API:
    build_pdf_report(report, evaluation=None, generated_at=None) -> bytes
    report_filename(report) -> str

The report dict is the analysis result produced by ``analyzer.py``; every
field is read defensively with ``.get`` so older or partial reports still
render.  No personal details and no local filesystem paths are printed:
absolute paths that somehow reach a text field are reduced to a
repository-relative tail or a bare file name before rendering.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import zlib
from datetime import datetime, timezone

__all__ = ["build_pdf_report", "report_filename"]

# ---------------------------------------------------------------------------
# Page geometry and palette
# ---------------------------------------------------------------------------

PAGE_W = 595.28   # A4
PAGE_H = 841.89
MARGIN = 42.0
CONTENT_W = PAGE_W - 2 * MARGIN
BOTTOM = 56.0     # lowest y content may reach (footer sits below this)
TOP_Y = PAGE_H - 64.0  # content top on pages after the first


def _rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16) / 255.0,
            int(h[2:4], 16) / 255.0,
            int(h[4:6], 16) / 255.0)


NAVY = _rgb("0B1F3A")
NAVY_SOFT = _rgb("16365F")
TEAL = _rgb("14B8A6")
TEAL_DARK = _rgb("0F766E")
INK = _rgb("1F2937")
GREY = _rgb("64748B")
LIGHT = _rgb("EEF4F8")
ALT_ROW = _rgb("F8FAFC")
BORDER = _rgb("D9E2EC")
WHITE = (1.0, 1.0, 1.0)
RED = _rgb("B91C1C")
RED_BG = _rgb("FEF2F2")
AMBER = _rgb("B45309")
AMBER_BG = _rgb("FFFBEB")
GREEN = _rgb("15803D")
GREEN_BG = _rgb("F0FDF4")
GREY_BG = _rgb("F1F5F9")

MAX_AFFECTED_ROWS = 50
MAX_TEST_ROWS = 50
MAX_CHANGED_LISTED = 30

# ---------------------------------------------------------------------------
# Fonts: Helvetica / Helvetica-Bold / Helvetica-Oblique / Courier (Type 1).
# Widths are the standard AFM advance widths (units per 1000 em) for the
# printable ASCII range; anything else falls back to a close approximation.
# ---------------------------------------------------------------------------

_HELVETICA = (
    "278 278 355 556 556 889 667 222 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
    "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
    "222 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 "
    "556 556 333 500 278 556 500 722 500 500 500 334 260 334 584"
)
_HELVETICA_BOLD = (
    "278 333 474 556 556 889 722 278 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 333 333 584 584 584 611 "
    "975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 333 278 333 474 556 "
    "278 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 "
    "611 611 389 556 333 611 556 722 556 556 500 334 280 334 584"
)

FONTS = {
    "regular": ("F1", "Helvetica",
                [int(w) for w in _HELVETICA.split()]),
    "bold": ("F2", "Helvetica-Bold",
             [int(w) for w in _HELVETICA_BOLD.split()]),
    "italic": ("F3", "Helvetica-Oblique",
               [int(w) for w in _HELVETICA.split()]),
    "mono": ("F4", "Courier", None),          # fixed 600-unit advance
    "bold_italic": ("F5", "Helvetica-BoldOblique",
                    [int(w) for w in _HELVETICA_BOLD.split()]),
}


def _text_width(text: str, font: str, size: float) -> float:
    widths = FONTS[font][2]
    if widths is None:
        return len(text) * 0.6 * size
    total = 0
    for ch in text:
        code = ord(ch)
        if 32 <= code <= 126:
            total += widths[code - 32]
        elif ch == "•":
            total += 350
        elif ch in "–—":
            total += 556
        else:
            total += 556
    return total * size / 1000.0


# ---------------------------------------------------------------------------
# Text hygiene: unicode -> WinAnsi-safe, and never leak local paths.
# ---------------------------------------------------------------------------

_CHAR_MAP = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"',
    "–": "-", "—": "-", "―": "-", "−": "-", "‑": "-",
    "…": "...", "→": "->", "←": "<-", "⇒": "=>",
    "≥": ">=", "≤": "<=", "≠": "!=", "≈": "~",
    "✓": "yes", "✔": "yes", "✗": "no", "✘": "no",
    "⚠": "!", "★": "*", "·": "-", " ": " ",
    "​": "", "‌": "", "‍": "", "﻿": "",
}

_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:\\(?:[^\s\\]+\\)*[^\s\\]*")
_UNC_PATH = re.compile(r"\\\\[^\s\\]+(?:\\[^\s\\]+)+")
_FILE_URL = re.compile(r"file://[^\s\"')]+")
_UNIX_PATH = re.compile(
    r"(?<![\w.:/-])/(?:home|Users|tmp|var|private|root|mnt|media|opt|etc|usr)"
    r"(?:/[^\s\"')]+)+")
_HOME_PATH = re.compile(r"(?<![\w])~/(?:[^\s\"')]+)")


def _path_tail(raw: str) -> str:
    """Reduce an absolute local path to a repo-relative tail or file name."""
    parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
    if "src" in parts:
        idx = parts.index("src")
        if idx > 0:
            return "/".join(parts[idx - 1:])
    return parts[-1] if parts else raw


def _scrub_local_paths(text: str) -> str:
    def replace(match: re.Match) -> str:
        raw = match.group(0)
        # An absolute path into a source tree keeps its repository-
        # relative tail; anything else is removed outright so neither
        # the directory nor the file name of a local path is printed.
        if "/src/" in raw.replace("\\", "/"):
            return _path_tail(raw)
        return "[local path removed]"

    text = _FILE_URL.sub(replace, text)
    text = _WINDOWS_PATH.sub(replace, text)
    text = _UNC_PATH.sub(replace, text)
    text = _UNIX_PATH.sub(replace, text)
    text = _HOME_PATH.sub(replace, text)
    return text


def _clean(value) -> str:
    """Convert any value to WinAnsi-safe, path-scrubbed display text."""
    if value is None:
        return ""
    text = str(value)
    for src, dst in _CHAR_MAP.items():
        if src in text:
            text = text.replace(src, dst)
    text = _scrub_local_paths(text)
    out: list[str] = []
    for ch in text:
        if ch == "\n":
            out.append("\n")
            continue
        if ord(ch) < 32 or ord(ch) == 127:
            out.append(" ")
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
            continue
        except UnicodeEncodeError:
            pass
        # Transliterate where possible (e.g. accented letters), else '?'.
        decomposed = unicodedata.normalize("NFKD", ch)
        ascii_part = "".join(c for c in decomposed
                             if ord(c) < 128 and not unicodedata.combining(c))
        out.append(ascii_part if ascii_part else "?")
    return "".join(out).strip()


def _path(value) -> str:
    """Display form of a repository-relative file path."""
    text = _clean(value).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        text = _path_tail(text)
    return text


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _score(value) -> str:
    return f"{_num(value):.3f}"


def _metric(value) -> str:
    return f"{_num(value):.4f}"


# ---------------------------------------------------------------------------
# Word wrapping with break opportunities inside long paths / identifiers.
# ---------------------------------------------------------------------------

_BREAK_CHARS = "/_-.:"


def _break_long_word(word: str, font: str, size: float,
                     max_width: float) -> list[str]:
    """Split one over-wide token, preferring breaks after / _ - . : or at a
    camelCase boundary, falling back to a hard character split."""
    chunks: list[str] = []
    rest = word
    while rest and _text_width(rest, font, size) > max_width:
        # Largest prefix that fits.
        lo, hi = 1, len(rest)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _text_width(rest[:mid], font, size) <= max_width:
                lo = mid
            else:
                hi = mid - 1
        cut = lo
        # Prefer a natural break in the back half of the fitting prefix.
        best = -1
        for i in range(max(1, cut // 3), cut):
            if rest[i - 1] in _BREAK_CHARS:
                best = i
            elif rest[i - 1].islower() and rest[i].isupper():
                best = i
        if best > 0:
            cut = best
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks or [""]


def _wrap(text: str, font: str, size: float, max_width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = [w for w in paragraph.split(" ") if w != ""]
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}" if current else word
            if _text_width(candidate, font, size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
            if _text_width(word, font, size) <= max_width:
                current = word
            else:
                chunks = _break_long_word(word, font, size, max_width)
                lines.extend(chunks[:-1])
                current = chunks[-1]
        if current:
            lines.append(current)
    return lines or [""]


# ---------------------------------------------------------------------------
# Low-level document builder: pages of PDF content-stream operators.
# ---------------------------------------------------------------------------

def _escape(text: str) -> str:
    raw = text.encode("cp1252", errors="replace")
    out: list[str] = []
    for byte in raw:
        ch = chr(byte)
        if ch in "\\()":
            out.append("\\" + ch)
        elif 32 <= byte <= 126:
            out.append(ch)
        else:
            out.append(f"\\{byte:03o}")
    return "".join(out)


def _color_op(color: tuple[float, float, float], stroke: bool = False) -> str:
    r, g, b = color
    return f"{r:.3f} {g:.3f} {b:.3f} {'RG' if stroke else 'rg'}"


class _Doc:
    def __init__(self) -> None:
        self.pages: list[list[str]] = [[]]
        self.y = PAGE_H  # cursor: y of the top of the next block

    # -- page management ----------------------------------------------------
    @property
    def ops(self) -> list[str]:
        return self.pages[-1]

    def new_page(self) -> None:
        self.pages.append([])
        self.y = TOP_Y

    def ensure(self, height: float) -> bool:
        """Start a new page if ``height`` does not fit. True if it broke."""
        if self.y - height < BOTTOM:
            self.new_page()
            return True
        return False

    # -- primitives ---------------------------------------------------------
    def rect(self, x: float, y_top: float, w: float, h: float,
             fill=None, stroke=None, line_width: float = 0.6) -> None:
        if fill is not None:
            self.ops.append(_color_op(fill))
        if stroke is not None:
            self.ops.append(_color_op(stroke, stroke=True))
            self.ops.append(f"{line_width:.2f} w")
        mode = "B" if (fill is not None and stroke is not None) else \
            ("f" if fill is not None else "S")
        self.ops.append(
            f"{x:.2f} {y_top - h:.2f} {w:.2f} {h:.2f} re {mode}")

    def line(self, x1: float, y1: float, x2: float, y2: float,
             color=BORDER, width: float = 0.6) -> None:
        self.ops.append(_color_op(color, stroke=True))
        self.ops.append(f"{width:.2f} w")
        self.ops.append(f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")

    def text(self, x: float, baseline: float, value: str,
             font: str = "regular", size: float = 9.5,
             color=INK) -> None:
        if not value:
            return
        self.ops.append(_color_op(color))
        self.ops.append(
            f"BT /{FONTS[font][0]} {size:.2f} Tf "
            f"{x:.2f} {baseline:.2f} Td ({_escape(value)}) Tj ET")

    def text_right(self, x_right: float, baseline: float, value: str,
                   font: str = "regular", size: float = 9.5,
                   color=INK) -> None:
        self.text(x_right - _text_width(value, font, size), baseline,
                  value, font, size, color)

    def text_center(self, x_center: float, baseline: float, value: str,
                    font: str = "regular", size: float = 9.5,
                    color=INK) -> None:
        self.text(x_center - _text_width(value, font, size) / 2.0,
                  baseline, value, font, size, color)

    # -- flowing blocks -----------------------------------------------------
    def spacer(self, height: float) -> None:
        self.y -= height

    def paragraph(self, value: str, font: str = "regular",
                  size: float = 9.5, color=INK, x: float = MARGIN,
                  width: float = CONTENT_W, leading: float | None = None,
                  space_after: float = 5.0) -> None:
        leading = leading or size * 1.42
        for line_text in _wrap(value, font, size, width):
            self.ensure(leading)
            self.text(x, self.y - size, line_text, font, size, color)
            self.y -= leading
        self.y -= space_after

    def bullet(self, value: str, size: float = 9.5, color=INK,
               font: str = "regular", space_after: float = 3.0) -> None:
        leading = size * 1.42
        indent = 14.0
        lines = _wrap(value, font, size, CONTENT_W - indent)
        for i, line_text in enumerate(lines):
            self.ensure(leading)
            if i == 0:
                self.text(MARGIN + 2, self.y - size, "•",
                          "bold", size, TEAL_DARK)
            self.text(MARGIN + indent, self.y - size, line_text,
                      font, size, color)
            self.y -= leading
        self.y -= space_after

    def heading(self, number: str, title: str) -> None:
        # Keep the heading with a meaningful chunk of its section.
        self.ensure(110)
        self.spacer(10)
        self.text(MARGIN, self.y - 13, number, "bold", 13, TEAL_DARK)
        num_w = _text_width(number + "  ", "bold", 13)
        self.text(MARGIN + num_w, self.y - 13, title, "bold", 13, NAVY)
        self.y -= 20
        self.rect(MARGIN, self.y, 34, 2.4, fill=TEAL)
        self.line(MARGIN + 34, self.y - 1.2, MARGIN + CONTENT_W,
                  self.y - 1.2, color=BORDER, width=0.7)
        self.y -= 12

    def subheading(self, title: str) -> None:
        self.ensure(30)
        self.spacer(4)
        self.text(MARGIN, self.y - 10.5, title, "bold", 10.5, NAVY_SOFT)
        self.y -= 18

    def note_box(self, value: str, fill=LIGHT, accent=TEAL,
                 size: float = 9.0, font: str = "regular") -> None:
        leading = size * 1.42
        pad = 9.0
        lines = _wrap(value, font, size, CONTENT_W - 2 * pad - 6)
        height = len(lines) * leading + 2 * pad - 3
        if height > TOP_Y - BOTTOM:  # pathological: flow as plain text
            self.paragraph(value, font=font, size=size)
            return
        self.ensure(height + 6)
        self.rect(MARGIN, self.y, CONTENT_W, height, fill=fill)
        self.rect(MARGIN, self.y, 3.5, height, fill=accent)
        ty = self.y - pad
        for line_text in lines:
            self.text(MARGIN + pad + 6, ty - size, line_text,
                      font, size, INK)
            ty -= leading
        self.y -= height + 8

    # -- tables -------------------------------------------------------------
    def table(self, columns: list[dict], rows: list[list[dict]],
              header_size: float = 7.0) -> None:
        """columns: [{title, width, align}]; rows: cells {text, font, size,
        color, align}.  Header repeats when the table splits across pages."""
        total_w = sum(c["width"] for c in columns)
        scale = CONTENT_W / total_w
        widths = [c["width"] * scale for c in columns]
        xs = [MARGIN]
        for w in widths[:-1]:
            xs.append(xs[-1] + w)
        pad_x, pad_y = 5.0, 3.5

        def cell_lines(cell: dict, width: float) -> list[str]:
            size = cell.get("size", 8.0)
            return _wrap(cell.get("text", ""), cell.get("font", "regular"),
                         size, width - 2 * pad_x)

        def row_height(cells: list[dict]) -> float:
            height = 0.0
            for cell, width in zip(cells, widths):
                size = cell.get("size", 8.0)
                lines = cell_lines(cell, width)
                height = max(height, len(lines) * size * 1.35)
            return height + 2 * pad_y

        header_cells = [{"text": c["title"], "font": "bold",
                         "size": header_size, "color": WHITE,
                         "align": c.get("align", "left")} for c in columns]
        header_h = row_height(header_cells)

        def draw_row(cells: list[dict], height: float, fill,
                     is_header: bool = False) -> None:
            top = self.y
            if fill is not None:
                self.rect(MARGIN, top, CONTENT_W, height, fill=fill)
            for cell, x, width in zip(cells, xs, widths):
                size = cell.get("size", 8.0)
                font = cell.get("font", "regular")
                lines = cell_lines(cell, width)
                # Truncate a single row taller than a whole page.
                max_lines = max(1, int((height - 2 * pad_y) / (size * 1.35)))
                if len(lines) > max_lines:
                    lines = lines[:max_lines]
                    lines[-1] = lines[-1].rstrip() + "..."
                ty = top - pad_y
                for line_text in lines:
                    align = cell.get("align", "left")
                    line_w = _text_width(line_text, font, size)
                    if align == "right":
                        tx = x + width - pad_x - line_w
                    elif align == "center":
                        tx = x + (width - line_w) / 2.0
                    else:
                        tx = x + pad_x
                    self.text(tx, ty - size, line_text, font, size,
                              cell.get("color", INK))
                    ty -= size * 1.35
            # Borders: bottom rule + vertical separators.
            self.line(MARGIN, top - height, MARGIN + CONTENT_W,
                      top - height, color=BORDER, width=0.5)
            for x in xs[1:]:
                self.line(x, top, x, top - height, color=BORDER, width=0.4)
            self.line(MARGIN, top, MARGIN, top - height,
                      color=BORDER, width=0.5)
            self.line(MARGIN + CONTENT_W, top, MARGIN + CONTENT_W,
                      top - height, color=BORDER, width=0.5)
            self.y -= height

        def draw_header() -> None:
            self.ensure(header_h + 14)
            draw_row(header_cells, header_h, NAVY, is_header=True)

        draw_header()
        usable = TOP_Y - BOTTOM - header_h
        for index, cells in enumerate(rows):
            height = row_height(cells)
            if height > usable:
                height = usable
            if self.y - height < BOTTOM:
                self.new_page()
                draw_header()
            fill = ALT_ROW if index % 2 == 1 else WHITE
            draw_row(cells, height, fill)
        self.y -= 8


# ---------------------------------------------------------------------------
# Report content
# ---------------------------------------------------------------------------

def _repo_name(report: dict) -> str:
    repo = _as_dict(report.get("repo"))
    name = _clean(repo.get("full_name") or repo.get("name"))
    if name:
        return name
    raw_project = str(report.get("project") or "")
    if raw_project:
        # Project should be a bare name; never print a local path.
        if "/" in raw_project or "\\" in raw_project:
            raw_project = _path_tail(raw_project)
        project = _clean(raw_project)
        if project:
            return project
    return "Android project"


def _short_sha(report: dict) -> str:
    commit = _as_dict(report.get("commit"))
    sha = _clean(commit.get("short_sha"))
    if sha:
        return sha
    full = _clean(commit.get("sha"))
    return full[:7] if full else ""


def _source_type(report: dict) -> str:
    for key in ("source_type", "analysis_source", "source", "mode"):
        value = report.get(key)
        if isinstance(value, dict):
            value = value.get("type") or value.get("name")
        text = _clean(value)
        if text:
            return text.replace("_", " ").replace("-", " ").strip().capitalize()
    if _as_dict(report.get("repo")):
        return "GitHub repository"
    if _as_dict(report.get("commit")):
        return "Git commit"
    return "Project files"


def _overall_risk(report: dict, summary: dict) -> tuple[str, str, tuple, tuple]:
    """(level, explanation, accent colour, background colour)."""
    if report.get("empty_diff"):
        return ("None - empty diff",
                "The analyzed commit or diff changed no files, so there "
                "is nothing to rank and no regression risk to assess.",
                GREY, GREY_BG)
    high = _int(summary.get("high_risk"))
    medium = _int(summary.get("medium_risk"))
    low = _int(summary.get("low_risk"))
    rule = ("Rule: High when at least one affected file is in the High "
            "band, Medium when none is High but at least one is Medium, "
            "Low when only Low-band files are affected.")
    if high >= 1:
        return ("High",
                f"{high} high-risk and {medium} medium-risk file(s) in the "
                f"ranked list. Review the top of the affected-files table "
                f"and run the prioritized tests before merging. {rule}",
                RED, RED_BG)
    if medium >= 1:
        return ("Medium",
                f"No high-risk files, but {medium} medium-risk file(s) "
                f"are linked to this change. Run the prioritized tests "
                f"before merging. {rule}",
                AMBER, AMBER_BG)
    if low >= 1:
        return ("Low",
                f"Only low-risk files ({low}) are linked to this change. "
                f"A focused smoke test of the changed area should be "
                f"enough. {rule}",
                GREEN, GREEN_BG)
    return ("None",
            "No affected files scored above the reporting threshold. "
            + rule, GREY, GREY_BG)


def _header_band(doc: _Doc, report: dict, generated_label: str) -> None:
    band_h = 122.0
    doc.rect(0, PAGE_H, PAGE_W, band_h, fill=NAVY)
    doc.rect(0, PAGE_H - band_h, PAGE_W, 5, fill=TEAL)
    # Subtle side accent block.
    doc.rect(PAGE_W - 128, PAGE_H, 128, band_h, fill=NAVY_SOFT)

    version = _clean(report.get("version"))
    doc.text(MARGIN, PAGE_H - 34, "C H A N G E M I N D   A I",
             "bold", 9, TEAL)
    doc.text(MARGIN, PAGE_H - 62, "Change Impact Analysis Report",
             "bold", 21, WHITE)
    subtitle_lines = _wrap(_repo_name(report), "regular", 11.5,
                           CONTENT_W - 150)
    ty = PAGE_H - 84
    for line_text in subtitle_lines[:2]:
        doc.text(MARGIN, ty, line_text, "regular", 11.5,
                 _rgb("C7D6E8"))
        ty -= 15

    right = PAGE_W - MARGIN
    if version:
        doc.text_right(right, PAGE_H - 34, f"v{version}", "bold", 10, WHITE)
    doc.text_right(right, PAGE_H - 52, "Generated", "regular", 7.5,
                   _rgb("9FB4CC"))
    gen_lines = _wrap(generated_label, "regular", 8.5, 118)
    ty = PAGE_H - 66
    for line_text in gen_lines[:3]:
        doc.text_right(right, ty, line_text, "regular", 8.5, WHITE)
        ty -= 12
    sha = _short_sha(report)
    if sha:
        doc.text_right(right, PAGE_H - 108, f"commit {sha}",
                       "mono", 8.5, TEAL)

    doc.y = PAGE_H - band_h - 24


def _meta_table(doc: _Doc, report: dict, generated_label: str) -> None:
    repo = _as_dict(report.get("repo"))
    commit = _as_dict(report.get("commit"))
    rows: list[tuple[str, str]] = []
    rows.append(("Repository" if repo else "Project", _repo_name(report)))
    if _clean(repo.get("html_url")):
        rows.append(("Repository URL", _clean(repo.get("html_url"))))
    branch = _clean(repo.get("branch") or report.get("branch"))
    if branch:
        rows.append(("Branch", branch))
    sha = _short_sha(report)
    if sha:
        full = _clean(commit.get("sha"))
        rows.append(("Commit", full if full and full != sha else sha))
    message = _clean(commit.get("message"))
    if message:
        rows.append(("Commit message", message[:400]))
    author = _clean(commit.get("author"))
    date = _clean(commit.get("date"))
    if author or date:
        rows.append(("Author / date",
                     "  |  ".join(p for p in (author, date) if p)))
    rows.append(("Source", _source_type(report)))
    rows.append(("Generated", generated_label))
    version = _clean(report.get("version"))
    tool = _clean(report.get("tool")) or "ChangeMind AI"
    rows.append(("Tool", f"{tool} v{version}" if version else tool))

    doc.table(
        [{"title": "Field", "width": 128},
         {"title": "Detail", "width": 383}],
        [[{"text": label, "font": "bold", "size": 8.5, "color": NAVY},
          {"text": value, "size": 8.5}] for label, value in rows],
        header_size=7.0)


def _stat_cards(doc: _Doc, cards: list[tuple[str, str]]) -> None:
    gap = 8.0
    card_w = (CONTENT_W - gap * (len(cards) - 1)) / len(cards)
    card_h = 54.0
    doc.ensure(card_h + 8)
    top = doc.y
    for i, (value, label) in enumerate(cards):
        x = MARGIN + i * (card_w + gap)
        doc.rect(x, top, card_w, card_h, fill=LIGHT, stroke=BORDER,
                 line_width=0.5)
        doc.rect(x, top, card_w, 3, fill=TEAL)
        doc.text_center(x + card_w / 2, top - 28, value, "bold", 16, NAVY)
        for j, line_text in enumerate(
                _wrap(label.upper(), "bold", 6.5, card_w - 10)[:2]):
            doc.text_center(x + card_w / 2, top - 41 - j * 8, line_text,
                            "bold", 6.5, GREY)
    doc.y = top - card_h - 10


def _changed_file_entries(report: dict) -> list[str]:
    commit = _as_dict(report.get("commit"))
    detail = {}
    for item in _as_list(commit.get("changed_files_detail")):
        if isinstance(item, dict) and item.get("path"):
            detail[_path(item.get("path"))] = item
    entries: list[str] = []
    for item in _as_list(report.get("changed_files")):
        if isinstance(item, dict):
            path = _path(item.get("path") or item.get("name"))
            info = item
        else:
            path = _path(item)
            info = detail.get(path, {})
        if not path:
            continue
        suffix = ""
        status = _clean(info.get("status"))
        additions = info.get("additions")
        deletions = info.get("deletions")
        bits = []
        if status:
            bits.append(status)
        if additions is not None or deletions is not None:
            bits.append(f"+{_int(additions)} / -{_int(deletions)} lines")
        if bits:
            suffix = "  (" + ", ".join(bits) + ")"
        entries.append(path + suffix)
    # Detail rows for files not in changed_files (defensive).
    known = {e.split("  (")[0] for e in entries}
    for path, info in detail.items():
        if path not in known:
            bits = []
            if _clean(info.get("status")):
                bits.append(_clean(info.get("status")))
            if info.get("additions") is not None or \
                    info.get("deletions") is not None:
                bits.append(f"+{_int(info.get('additions'))} / "
                            f"-{_int(info.get('deletions'))} lines")
            entries.append(path + (f"  ({', '.join(bits)})" if bits else ""))
    return entries


def _executive_summary(doc: _Doc, report: dict, summary: dict) -> None:
    doc.heading("1", "Executive Summary")
    level, explanation, accent, bg = _overall_risk(report, summary)
    doc.note_box(f"Overall risk: {level}.  {explanation}",
                 fill=bg, accent=accent, size=9.5, font="regular")

    affected_shown = _int(summary.get("affected_files"),
                          len(_as_list(report.get("affected"))))
    affected_total = _int(summary.get("total_affected_files"),
                          affected_shown)
    _stat_cards(doc, [
        (f"{affected_shown}" + (f" / {affected_total}"
                                if affected_total != affected_shown else ""),
         "Affected files (ranked / total)"),
        (str(_int(summary.get("files_scanned"))), "Source files scanned"),
        (str(_int(summary.get("graph_edges"))), "Dependency graph edges"),
        (str(_int(summary.get("tests_to_run_first"))),
         "Tests to run first"),
    ])

    doc.table(
        [{"title": "Measure", "width": 255},
         {"title": "Value", "width": 128, "align": "right"},
         {"title": "Measure", "width": 255},
         {"title": "Value", "width": 128, "align": "right"}],
        [
            [{"text": "High-risk files (ranked list)", "size": 8.5},
             {"text": str(_int(summary.get("high_risk"))), "size": 8.5,
              "align": "right", "font": "bold", "color": RED},
             {"text": "Java / Kotlin / XML files", "size": 8.5},
             {"text": f"{_int(summary.get('java_files'))} / "
                      f"{_int(summary.get('kotlin_files'))} / "
                      f"{_int(summary.get('xml_files'))}",
              "size": 8.5, "align": "right"}],
            [{"text": "Medium-risk files (ranked list)", "size": 8.5},
             {"text": str(_int(summary.get("medium_risk"))), "size": 8.5,
              "align": "right", "font": "bold", "color": AMBER},
             {"text": "Test files in project", "size": 8.5},
             {"text": str(_int(summary.get("test_files"))), "size": 8.5,
              "align": "right"}],
            [{"text": "Low-risk files (ranked list)", "size": 8.5},
             {"text": str(_int(summary.get("low_risk"))), "size": 8.5,
              "align": "right", "font": "bold", "color": GREEN},
             {"text": "Change history available", "size": 8.5},
             {"text": "Yes" if summary.get("history_available") else "No",
              "size": 8.5, "align": "right"}],
        ])

    if report.get("empty_diff"):
        message = _clean(report.get("message")) or \
            "This commit or diff changed no files."
        doc.paragraph(message + " The sections below therefore contain "
                      "no affected files and no regression tests; the "
                      "methodology and limitations still describe how a "
                      "non-empty change would be analyzed.")
    else:
        changed = _changed_file_entries(report)
        doc.paragraph(
            f"ChangeMind statically analyzed {len(changed)} changed "
            f"file(s) against {_int(summary.get('files_scanned'))} scanned "
            f"Java/Kotlin/XML source files and "
            f"{_int(summary.get('graph_edges'))} dependency edges, then "
            f"ranked {affected_total} potentially affected file(s) by "
            f"hybrid structural, semantic and history risk. "
            f"{_int(summary.get('tests_to_run_first'))} regression "
            f"test(s) are queued first in section 3.")

    doc.subheading("Changed files")
    changed = _changed_file_entries(report)
    if not changed:
        doc.paragraph("No changed files were recorded for this analysis.",
                      color=GREY)
        return
    for entry in changed[:MAX_CHANGED_LISTED]:
        doc.bullet(entry, size=8.5, font="mono", space_after=1.5)
    if len(changed) > MAX_CHANGED_LISTED:
        doc.paragraph(
            f"... and {len(changed) - MAX_CHANGED_LISTED} more changed "
            f"file(s) not listed here.", size=8.5, color=GREY)


def _band_color(band: str):
    lowered = band.strip().lower()
    if lowered == "high":
        return RED
    if lowered == "medium":
        return AMBER
    if lowered == "low":
        return GREEN
    return GREY


def _affected_section(doc: _Doc, report: dict, summary: dict) -> None:
    doc.heading("2", "Affected Files")
    affected = [a for a in _as_list(report.get("affected"))
                if isinstance(a, dict)]
    total = _int(summary.get("total_affected_files"), len(affected))
    if not affected:
        if report.get("empty_diff"):
            message = _clean(report.get("message")) or \
                "This commit or diff changed no files."
            doc.note_box(message + " No affected files were ranked.",
                         fill=GREY_BG, accent=GREY)
        else:
            doc.note_box("No files scored above the reporting threshold "
                         "for this change.", fill=GREEN_BG, accent=GREEN)
        return

    doc.paragraph(
        "Files most likely to be impacted by the change, highest risk "
        "first. Struct. = structural dependency score, Sem. = semantic "
        "similarity, Hist. = co-change history score; each signal ranges "
        "from 0 to 1 and the risk score is their weighted combination "
        "(section 4).", size=9.0, color=GREY)

    rows = []
    for index, item in enumerate(affected[:MAX_AFFECTED_ROWS], start=1):
        reasons = item.get("reasons")
        if isinstance(reasons, list) and reasons:
            top_reason = _clean(reasons[0])
        else:
            top_reason = _clean(reasons) or _clean(item.get("reason"))
        band = _clean(item.get("band")) or "-"
        rows.append([
            {"text": str(index), "size": 8.0, "align": "right",
             "color": GREY},
            {"text": _path(item.get("path") or item.get("name")),
             "size": 7.4},
            {"text": _score(item.get("risk")), "size": 8.0,
             "align": "right", "font": "bold"},
            {"text": band, "size": 8.0, "font": "bold",
             "color": _band_color(band)},
            {"text": _score(item.get("structural")), "size": 8.0,
             "align": "right"},
            {"text": _score(item.get("semantic")), "size": 8.0,
             "align": "right"},
            {"text": _score(item.get("history")), "size": 8.0,
             "align": "right"},
            {"text": top_reason or "-", "size": 7.4, "color": INK},
        ])
    doc.table(
        [{"title": "#", "width": 22, "align": "right"},
         {"title": "File", "width": 152},
         {"title": "Risk", "width": 38, "align": "right"},
         {"title": "Band", "width": 46},
         {"title": "Struct.", "width": 42, "align": "right"},
         {"title": "Sem.", "width": 38, "align": "right"},
         {"title": "Hist.", "width": 38, "align": "right"},
         {"title": "Top reason", "width": 165}],
        rows)
    shown = min(len(affected), MAX_AFFECTED_ROWS)
    if total > shown or len(affected) > shown:
        doc.paragraph(
            f"Showing the top {shown} of {max(total, len(affected))} "
            f"affected files; the full ranked list is available in the "
            f"ChangeMind dashboard.", size=8.5, color=GREY)


def _tests_section(doc: _Doc, report: dict, summary: dict) -> None:
    doc.heading("3", "Regression Test Queue")
    tests = [t for t in _as_list(report.get("prioritized_tests"))
             if isinstance(t, dict)]
    if not tests:
        if report.get("empty_diff"):
            text = ("No regression tests are queued because the analyzed "
                    "diff is empty.")
        elif _int(summary.get("test_files")) == 0:
            text = ("No regression tests are queued: no test files were "
                    "found among the scanned sources, so there is nothing "
                    "to prioritize. Adding unit tests around the changed "
                    "area is recommended.")
        else:
            text = ("No regression tests are queued: no test file was "
                    "linked to this change above the reporting threshold. "
                    "A manual smoke test of the changed screens is still "
                    "recommended.")
        doc.note_box(text, fill=GREY_BG, accent=GREY)
        return

    doc.paragraph(
        "Run these tests first, in order. Commands are suggestions for "
        "your own machine or CI - ChangeMind never executes code from the "
        "analyzed repository.", size=9.0, color=GREY)
    rows = []
    for index, test in enumerate(tests[:MAX_TEST_ROWS], start=1):
        order = _int(test.get("run_order") or test.get("order"), index)
        path = _path(test.get("path") or test.get("name"))
        reason = _clean(test.get("reason"))
        label = path + (f"\n{reason}" if reason else "")
        band = _clean(test.get("band"))
        risk_text = _score(test.get("risk")) + (f" ({band})" if band else "")
        rows.append([
            {"text": str(order), "size": 8.5, "align": "right",
             "font": "bold", "color": NAVY},
            {"text": label, "size": 7.4},
            {"text": _clean(test.get("test_type") or test.get("type"))
                     or "-", "size": 8.0},
            {"text": risk_text, "size": 8.0, "align": "right"},
            {"text": _clean(test.get("gradle_command")
                            or test.get("command")) or "-",
             "size": 6.6, "font": "mono"},
        ])
    doc.table(
        [{"title": "Order", "width": 36, "align": "right"},
         {"title": "Test file", "width": 176},
         {"title": "Type", "width": 66},
         {"title": "Risk", "width": 62, "align": "right"},
         {"title": "Suggested Gradle command", "width": 201}],
        rows)
    if len(tests) > MAX_TEST_ROWS:
        doc.paragraph(
            f"Showing the first {MAX_TEST_ROWS} of {len(tests)} queued "
            f"tests.", size=8.5, color=GREY)


def _weights(report: dict) -> dict:
    raw = _as_dict(report.get("weights"))
    weights = {
        "structural": max(0.0, _num(raw.get("structural"), 0.50)),
        "semantic": max(0.0, _num(raw.get("semantic"), 0.30)),
        "history": max(0.0, _num(raw.get("history"), 0.20)),
    }
    total = sum(weights.values()) or 1.0
    return {k: v / total for k, v in weights.items()}


def _methodology_section(doc: _Doc, report: dict, summary: dict) -> None:
    doc.heading("4", "Methodology")
    weights = _weights(report)
    doc.paragraph(
        "ChangeMind ranks every candidate file with a hybrid risk score "
        "that blends three independent signals. The weights used for "
        "this report were:")
    # Weight bars.
    labels = [("structural", "Structural (dependency graph)"),
              ("semantic", "Semantic (code similarity)"),
              ("history", "History (co-change)")]
    bar_x = MARGIN + 196
    bar_w = CONTENT_W - 196 - 58
    for key, label in labels:
        doc.ensure(20)
        top = doc.y
        doc.text(MARGIN, top - 9.5, label, "regular", 9.0, INK)
        doc.rect(bar_x, top - 1, bar_w, 9, fill=LIGHT, stroke=BORDER,
                 line_width=0.4)
        doc.rect(bar_x, top - 1, max(2.0, bar_w * weights[key]), 9,
                 fill=TEAL)
        doc.text(bar_x + bar_w + 8, top - 9.5,
                 f"{weights[key]:.2f}", "bold", 9.0, NAVY)
        doc.y -= 18
    doc.spacer(2)
    doc.note_box(
        f"risk = {weights['structural']:.2f} x structural + "
        f"{weights['semantic']:.2f} x semantic + "
        f"{weights['history']:.2f} x history\n"
        f"Bands: High >= 0.45, Medium >= 0.22, Low < 0.22.",
        fill=LIGHT, accent=NAVY, size=8.8, font="mono")

    doc.bullet(
        "Structural: Java, Kotlin and XML sources are parsed statically "
        "into a dependency graph (imports, type references, layout and "
        "resource links, manifest entries). Files that depend directly "
        "on a changed file score highest; the score decays with graph "
        "distance.")
    backend = _as_dict(report.get("semantic_backend"))
    used = _clean(backend.get("used"))
    model = _clean(backend.get("model"))
    requested = _clean(backend.get("requested"))
    fallback = _clean(backend.get("fallback_reason"))
    if used and "tf" not in used.lower() and "tfidf" not in \
            used.lower().replace("-", ""):
        semantic_text = (
            f"Semantic: similarity between the changed code and each "
            f"candidate file was computed with the '{used}' backend"
            + (f" (model: {model})" if model else "")
            + ". Files that talk about the same concepts as the change "
              "score higher, even without a direct dependency edge.")
        if requested and requested.lower() != used.lower():
            semantic_text += (f" The requested backend was "
                              f"'{requested}'.")
        if fallback:
            semantic_text += f" Fallback note: {fallback}"
        doc.bullet(semantic_text)
    else:
        semantic_text = (
            "Semantic: TF-IDF cosine similarity between the changed code "
            "and each candidate file (a lightweight text-matching "
            "baseline, not a trained model). Files that talk about the "
            "same concepts as the change score higher, even without a "
            "direct dependency edge.")
        if requested and requested.lower() not in ("tfidf", "tf-idf"):
            semantic_text += (f" The requested backend was "
                              f"'{requested}'.")
        if fallback:
            semantic_text += f" Fallback note: {fallback}"
        doc.bullet(semantic_text)
    history_note = "" if summary.get("history_available") else \
        " No earlier change history was available for this analysis, so " \
        "the history signal contributed 0 to every score."
    doc.bullet(
        "History: files that changed together with the changed files in "
        "earlier commits are likely to need attention again; the score "
        "is the co-change count normalized by the strongest co-change "
        "partner." + history_note)
    doc.bullet(
        "Safety: analysis is purely static. Code from the analyzed "
        "repository is never executed, built or tested by ChangeMind; "
        "the Gradle commands in section 3 are suggestions to run in "
        "your own environment.")


def _evaluation_section(doc: _Doc, evaluation: dict,
                        number: str) -> None:
    aggregate = _as_dict(evaluation.get("aggregate"))
    methods = _as_dict(aggregate.get("methods"))
    repositories = [r for r in _as_list(evaluation.get("repositories"))
                    if isinstance(r, dict)]
    if not methods and not repositories:
        return
    doc.heading(number, "Evaluation Benchmark (Published)")
    cases = _int(aggregate.get("cases"))
    repo_bits = []
    for repo in repositories:
        name = _clean(repo.get("name"))
        if name:
            repo_bits.append(f"{name} ({_int(repo.get('cases'))} cases)")
    intro = ("These figures come from ChangeMind's published co-change "
             "benchmark, not from the repository analyzed above, and "
             "they are not an accuracy claim for this change. In the "
             "benchmark, one changed file per historical commit seeds "
             "the analysis and the other files changed in that same "
             "commit are the ground truth (a co-change proxy), using "
             "only the parent tree and history strictly before the "
             "target commit.")
    if cases or repo_bits:
        intro += (f" The benchmark covers {cases} labelled cases"
                  + (f" across {len(repo_bits)} public Android "
                     f"repositories: " + "; ".join(repo_bits) + "."
                     if repo_bits else "."))
    doc.paragraph(intro, size=9.0)

    order = [("hybrid", "Hybrid (TF-IDF)"),
             ("hybrid_codebert", "Hybrid (CodeBERT)"),
             ("keyword", "Keyword baseline"),
             ("structural", "Structural only"),
             ("semantic", "Semantic only (TF-IDF)"),
             ("semantic_codebert", "Semantic only (CodeBERT)"),
             ("history", "History only")]
    rows = []
    for key, label in order:
        metrics = _as_dict(methods.get(key))
        if not metrics:
            continue
        is_hybrid = key.startswith("hybrid")
        font = "bold" if is_hybrid else "regular"
        color = NAVY if is_hybrid else INK
        rows.append([
            {"text": label, "size": 8.5, "font": font, "color": color},
            {"text": _metric(metrics.get("precision_at_5")), "size": 8.5,
             "align": "right", "font": font, "color": color},
            {"text": _metric(metrics.get("recall_at_10")), "size": 8.5,
             "align": "right", "font": font, "color": color},
            {"text": _metric(metrics.get("mrr")), "size": 8.5,
             "align": "right", "font": font, "color": color},
            {"text": _metric(metrics.get("f1_at_10")), "size": 8.5,
             "align": "right", "font": font, "color": color},
        ])
    if rows:
        doc.table(
            [{"title": "Method", "width": 190},
             {"title": "Precision@5", "width": 92, "align": "right"},
             {"title": "Recall@10", "width": 88, "align": "right"},
             {"title": "MRR", "width": 76, "align": "right"},
             {"title": "F1@10", "width": 76, "align": "right"}],
            rows)
        hybrid = _as_dict(methods.get("hybrid"))
        baselines = {k: _as_dict(methods.get(k)) for k, _ in order[2:]
                     if _as_dict(methods.get(k))}
        if hybrid and baselines:
            best_key = max(baselines,
                           key=lambda k: _num(baselines[k].get("f1_at_10")))
            best = baselines[best_key]
            hybrid_f1 = _num(hybrid.get("f1_at_10"))
            best_f1 = _num(best.get("f1_at_10"))
            if hybrid_f1 > best_f1:
                rel = (f" ({(hybrid_f1 - best_f1) / best_f1 * 100:.1f}% "
                       f"relative improvement)" if best_f1 > 0 else "")
                verdict = (
                    f"The hybrid (TF-IDF) score outperformed the "
                    f"strongest single-signal baseline ({best_key} only, "
                    f"F1@10 {_metric(best_f1)}) with F1@10 "
                    f"{_metric(hybrid_f1)}{rel}. ")
            else:
                verdict = (
                    f"The hybrid (TF-IDF) score reached F1@10 "
                    f"{_metric(hybrid_f1)} against the strongest "
                    f"single-signal baseline ({best_key} only, F1@10 "
                    f"{_metric(best_f1)}). ")
            comparison = _as_dict(evaluation.get("codebert_comparison"))
            if comparison:
                verdict += (
                    f"Hybrid (CodeBERT) versus hybrid (TF-IDF) on "
                    f"identical cases: F1@10 delta "
                    f"{_num(comparison.get('f1_at_10_delta')):+.4f}, "
                    f"MRR delta "
                    f"{_num(comparison.get('mrr_delta')):+.4f}; the "
                    f"predeclared adoption rule was "
                    f"{'met' if comparison.get('rule_met') else 'not met'}"
                    f", and TF-IDF remains the shipped default for a "
                    f"light install. ")
            doc.paragraph(
                verdict
                + "Co-change prediction is a proxy for impact, so these "
                "numbers should be read as ranking quality, not as "
                "proof that a flagged file will break.",
                size=9.0)
    tuning = _as_dict(evaluation.get("weight_tuning"))
    if tuning and tuning.get("adopt_tuned_weights") is False:
        doc.paragraph(
            "Grid-searched alternative weights did not meet the "
            "predeclared adoption rule on held-out cases, so the default "
            "weights above were kept.", size=8.5, color=GREY)


def _limitations_section(doc: _Doc, report: dict, number: str) -> None:
    doc.heading(number, "Limitations and Notes")
    limitations = [
        "Static analysis cannot see reflection, dynamic dispatch, "
        "runtime configuration, generated code or server-driven "
        "behaviour, so a file with a low score can still be affected.",
        "Semantic similarity indicates related code, not a proven "
        "dependency; treat the ranking as a review and testing order, "
        "not as a verdict that a file will break.",
        "History scores are only as good as the available commit "
        "history: shallow clones, squashed merges or one giant initial "
        "commit can inflate or flatten the signal.",
        "Only Java, Kotlin and XML sources are parsed. Changed files "
        "of other types (Gradle scripts, assets, documentation) seed "
        "the analysis through their diff text only.",
        "Suggested tests are prioritized, not executed, and test "
        "coverage is not measured; passing the queued tests does not "
        "guarantee the change is safe.",
    ]
    for item in limitations:
        doc.bullet(item, size=9.0)
    notes = []
    seen = set()
    for note in _as_list(report.get("notes")):
        text = _clean(note)
        if text and text.lower() not in seen:
            seen.add(text.lower())
            notes.append(text)
    message = _clean(report.get("message"))
    if message and message.lower() in seen:
        notes = [n for n in notes if n.lower() != message.lower()]
    if notes:
        doc.subheading("Notes from this analysis")
        for note in notes:
            doc.bullet(note, size=9.0)


# ---------------------------------------------------------------------------
# PDF assembly
# ---------------------------------------------------------------------------

def _generated_label(generated_at) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    if generated_at is None:
        return now.strftime("%d %b %Y, %H:%M UTC"), now
    if isinstance(generated_at, datetime):
        moment = generated_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.strftime("%d %b %Y, %H:%M UTC"), moment
    label = _clean(generated_at)
    parsed = None
    candidate = label.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        for fmt in ("%d %b %Y, %H:%M UTC", "%Y-%m-%d %H:%M:%S",
                    "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(label, fmt)
                break
            except ValueError:
                continue
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        # Present a parseable timestamp in one consistent format (UTC);
        # an unparseable label is shown exactly as supplied.
        label = parsed.astimezone(timezone.utc).strftime(
            "%d %b %Y, %H:%M UTC")
    return (label or now.strftime("%d %b %Y, %H:%M UTC"),
            parsed or now)


def _add_chrome(doc: _Doc, report: dict) -> None:
    """Running header (pages 2+) and footer with page numbers."""
    total = len(doc.pages)
    version = _clean(report.get("version"))
    left = "ChangeMind AI" + (f"  v{version}" if version else "")
    repo = _repo_name(report)
    for index, ops in enumerate(doc.pages):
        page_doc_ops = doc.pages[index]
        saved = doc.pages
        doc.pages = [page_doc_ops]
        if index > 0:
            doc.text(MARGIN, PAGE_H - 40,
                     "ChangeMind AI - Change Impact Analysis Report",
                     "bold", 8, NAVY)
            doc.text_right(PAGE_W - MARGIN, PAGE_H - 40, repo,
                           "regular", 8, GREY)
            doc.line(MARGIN, PAGE_H - 48, MARGIN + CONTENT_W,
                     PAGE_H - 48, color=TEAL, width=1.1)
        doc.line(MARGIN, 46, MARGIN + CONTENT_W, 46,
                 color=BORDER, width=0.6)
        doc.text(MARGIN, 34, left, "bold", 7.5, GREY)
        doc.text_center(PAGE_W / 2, 34,
                        "Static analysis only - analyzed code is never "
                        "executed", "regular", 7.5, GREY)
        doc.text_right(PAGE_W - MARGIN, 34,
                       f"Page {index + 1} of {total}",
                       "regular", 7.5, GREY)
        doc.pages = saved


def _assemble_pdf(doc: _Doc, report: dict, moment: datetime) -> bytes:
    streams = []
    for ops in doc.pages:
        raw = ("\n".join(ops) + "\n").encode("cp1252", errors="replace")
        streams.append(zlib.compress(raw, 9))

    font_names = ["regular", "bold", "italic", "mono", "bold_italic"]
    # Object layout: 1 catalog, 2 pages, 3..7 fonts, then page/content
    # pairs, finally the info dictionary.
    first_page_obj = 3 + len(font_names)
    page_objs = [first_page_obj + 2 * i for i in range(len(streams))]
    info_obj = first_page_obj + 2 * len(streams)

    objects: dict[int, bytes] = {}
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{n} 0 R" for n in page_objs)
    objects[2] = (f"<< /Type /Pages /Kids [{kids}] "
                  f"/Count {len(page_objs)} >>").encode("ascii")
    font_refs = []
    for i, key in enumerate(font_names):
        ref, base_font, _ = FONTS[key]
        objects[3 + i] = (
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{base_font} "
            f"/Encoding /WinAnsiEncoding >>").encode("ascii")
        font_refs.append(f"/{ref} {3 + i} 0 R")
    resources = "<< /Font << " + " ".join(font_refs) + " >> >>"
    for i, stream in enumerate(streams):
        page_obj = page_objs[i]
        content_obj = page_obj + 1
        objects[page_obj] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
            f"/Resources {resources} /Contents {content_obj} 0 R >>"
        ).encode("ascii")
        objects[content_obj] = (
            f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n"
            .encode("ascii") + stream + b"\nendstream")

    title = f"ChangeMind AI - Change Impact Report - {_repo_name(report)}"
    sha = _short_sha(report)
    if sha:
        title += f" ({sha})"
    date_str = moment.astimezone(timezone.utc).strftime(
        "D:%Y%m%d%H%M%SZ")
    objects[info_obj] = (
        f"<< /Title ({_escape(_clean(title))}) "
        f"/Author (ChangeMind AI) /Creator (ChangeMind AI) "
        f"/Producer (ChangeMind AI) "
        f"/Subject (Android change impact analysis report) "
        f"/Keywords (change impact analysis, Android, regression testing) "
        f"/CreationDate ({date_str}) /ModDate ({date_str}) >>"
    ).encode("cp1252", errors="replace")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += f"{number} 0 obj\n".encode("ascii")
        out += objects[number]
        out += b"\nendobj\n"
    xref_pos = len(out)
    size = info_obj + 1
    out += f"xref\n0 {size}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for number in range(1, size):
        out += f"{offsets[number]:010d} 00000 n \n".encode("ascii")
    doc_id = hashlib.md5(b"".join(streams) + title.encode(
        "cp1252", errors="replace")).hexdigest()
    out += (f"trailer\n<< /Size {size} /Root 1 0 R /Info {info_obj} 0 R "
            f"/ID [<{doc_id}><{doc_id}>] >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n").encode("ascii")
    return bytes(out)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_pdf_report(report: dict, evaluation: dict | None = None,
                     generated_at: str | None = None) -> bytes:
    """Build a professional multi-page PDF report from an analysis dict.

    ``evaluation`` is the optional published benchmark dict (the shape of
    ``docs/evaluation-results.json``); when supplied, a clearly labelled
    benchmark summary section is included.  ``generated_at`` may be an ISO
    timestamp or a pre-formatted label; the current UTC time is used when
    omitted.  Layout is deterministic for a given input.
    """
    report = _as_dict(report)
    summary = _as_dict(report.get("summary"))
    label, moment = _generated_label(generated_at)

    doc = _Doc()
    _header_band(doc, report, label)
    _meta_table(doc, report, label)
    _executive_summary(doc, report, summary)
    _affected_section(doc, report, summary)
    _tests_section(doc, report, summary)
    _methodology_section(doc, report, summary)
    next_number = 5
    if isinstance(evaluation, dict) and evaluation:
        _evaluation_section(doc, evaluation, str(next_number))
        next_number += 1
    _limitations_section(doc, report, str(next_number))
    _add_chrome(doc, report)
    return _assemble_pdf(doc, report, moment)


def _slug(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in normalized if ord(c) < 128)
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:64].strip("-")


def report_filename(report: dict) -> str:
    """Safe download filename, e.g. ``changemind-owner-repo-abc1234.pdf``."""
    report = _as_dict(report)
    name_slug = _slug(_repo_name(report)) or "report"
    sha = _slug(_short_sha(report))
    parts = ["changemind", name_slug]
    if sha:
        parts.append(sha[:12])
    return "-".join(parts) + ".pdf"
