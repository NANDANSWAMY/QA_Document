"""Turn PDF and Markdown files into small, citable passages.

Every passage keeps where it came from (page or line, plus the heading path) so the answer
screen can point at the exact spot. Passages are kept small on purpose: one numbered clause,
one bullet, one paragraph or one table row. Small passages make citations precise and stop
an answer from borrowing words from an unrelated sentence nearby.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

MAX_WORDS = 90  # longer paragraphs are split into sentence windows

NUMBERED = re.compile(r"^(\d+(?:\.\d+)+)\s+\S")          # 2.1 Passwords must ...
SECTION = re.compile(r"^(\d+)\.\s+(\S.*)$")               # 2. Passwords
BULLET = re.compile(r"^\s*(?:[-*+•▪]|\d+[.)])\s+")
MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
VERSION = re.compile(r"\bVersion\s*:?\s*\**\s*v?(\d+(?:\.\d+)*)", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


class ParseError(Exception):
    pass


@dataclass
class Passage:
    text: str                 # the exact text shown to the user and used for quote checks
    location: str             # human readable, e.g. "Page 1 · §3.1" or "Line 8 · Severity levels"
    heading: str              # heading path, searched together with the text
    page: int | None = None
    line: int | None = None


@dataclass
class ParsedDocument:
    title: str
    doc_version: str | None   # the version the document states about itself, if any
    full_text: str            # normalised text of the whole document, for quote verification
    passages: list[Passage] = field(default_factory=list)


def normalise(text: str) -> str:
    """Whitespace-insensitive form used for verifying quotes against the source."""
    text = text.replace(" ", " ").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def parse(filename: str, data: bytes) -> ParsedDocument:
    name = filename.lower()
    if name.endswith(".pdf"):
        return parse_pdf(data, filename)
    if name.endswith((".md", ".markdown", ".txt")):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ParseError("File is not valid UTF-8 text") from exc
        return parse_markdown(text, filename)
    raise ParseError("Unsupported file type (use .pdf, .md or .txt)")


# ---------------------------------------------------------------- PDF


def parse_pdf(data: bytes, filename: str) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    except (PdfReadError, ValueError, KeyError) as exc:
        raise ParseError(f"Could not read PDF: {exc}") from exc

    if not any(text.strip() for _, text in pages):
        raise ParseError("PDF has no extractable text (scanned PDFs need OCR, which is not included)")

    title = _first_line(pages[0][1]) or _stem(filename)
    passages: list[Passage] = []
    section = ""
    all_text: list[str] = []

    for page_no, text in pages:
        all_text.append(text)
        for unit_text, label, is_heading in _pdf_units(text):
            if is_heading:
                section = unit_text
                continue
            if unit_text == title:
                continue
            heading = " > ".join(p for p in (title, section) if p)
            loc = f"Page {page_no}" + (f" · §{label}" if label else (f" · {section}" if section else ""))
            if _is_metadata_line(unit_text):
                loc = f"Page {page_no} · document details"
            for piece in _split_long(unit_text):
                passages.append(Passage(piece, loc, heading, page=page_no))

    full = "\n".join(all_text)
    return ParsedDocument(title, _find_version(full), normalise(full), passages)


def _pdf_units(text: str):
    """Group extracted lines into (text, clause_label, is_heading) units.

    PDF extraction wraps long sentences onto several lines. A new unit starts at a numbered
    clause, a section heading or a bullet, or after a line that ends a sentence.
    """
    current: list[str] = []
    label = None

    def flush():
        nonlocal current, label
        if current:
            joined = re.sub(r"\s+", " ", " ".join(current)).strip()
            if joined:
                yield joined, label, False
        current, label = [], None

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            yield from flush()
            continue
        sec = SECTION.match(line)
        if sec and len(line) <= 70 and not line.endswith((".", ":")):
            yield from flush()
            yield line, None, True
            continue
        num = NUMBERED.match(line)
        if num or BULLET.match(line):
            yield from flush()
            label = num.group(1) if num else None
            current = [line]
            continue
        if current and not re.search(r"[.!?:]$", current[-1].strip()):
            current.append(line)          # wrapped continuation of the previous line
        else:
            yield from flush()
            current = [line]
    yield from flush()


# ---------------------------------------------------------------- Markdown


def parse_markdown(text: str, filename: str) -> ParsedDocument:
    lines = text.splitlines()
    passages: list[Passage] = []
    headings: list[tuple[int, str]] = []
    title = ""
    para: list[str] = []
    para_start = 0
    i = 0

    def heading_path() -> str:
        return " > ".join(h for _, h in headings)

    def location(line_no: int) -> str:
        last = headings[-1][1] if len(headings) > 1 or (headings and not title) else ""
        return f"Line {line_no}" + (f" · {last}" if last else "")

    def flush_para():
        nonlocal para
        if para:
            joined = _strip_md(" ".join(s.strip() for s in para))
            if joined:
                loc = (f"Line {para_start} · document details" if _is_metadata_line(joined)
                       else location(para_start))
                for piece in _split_long(joined):
                    passages.append(Passage(piece, loc, heading_path(), line=para_start))
        para = []

    while i < len(lines):
        line = lines[i]
        line_no = i + 1
        stripped = line.strip()

        h = MD_HEADING.match(stripped)
        if h:
            flush_para()
            level, name = len(h.group(1)), _strip_md(h.group(2))
            if not title and level == 1:
                title = name
            headings = [(lv, n) for lv, n in headings if lv < level] + [(level, name)]
            i += 1
            continue

        # A table is a header row followed by a separator row.
        if stripped.startswith("|") and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1]):
            flush_para()
            header = _cells(stripped)
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                cells = _cells(lines[j])
                pairs = [f"{h_}: {c}" for h_, c in zip(header, cells) if c]
                if pairs:
                    # Each row is its own passage with the column names attached, so
                    # "P1" and "15 minutes" can never be separated.
                    passages.append(Passage(
                        _strip_md(" | ".join(pairs)),
                        f"Line {j + 1} · table row" + (f" · {headings[-1][1]}" if headings else ""),
                        heading_path(), line=j + 1))
                j += 1
            i = j
            continue

        if not stripped:
            flush_para()
        elif BULLET.match(line):
            flush_para()
            para, para_start = [BULLET.sub("", line, count=1)], line_no
        else:
            if not para:
                para_start = line_no
            para.append(line)
        i += 1
    flush_para()

    title = title or _stem(filename)
    return ParsedDocument(title, _find_version(text), normalise(_strip_md(text)), passages)


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [_strip_md(c.strip()) for c in row.split("|")]


def _strip_md(text: str) -> str:
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: m.group(1) or m.group(2), text)
    text = re.sub(r"(?<!\w)[*_]([^*_]+)[*_](?!\w)", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- helpers


def _split_long(text: str) -> list[str]:
    if len(text.split()) <= MAX_WORDS:
        return [text]
    sentences = SENTENCE_END.split(text)
    out, cur = [], []
    for s in sentences:
        if cur and len(" ".join(cur + [s]).split()) > MAX_WORDS:
            out.append(" ".join(cur))
            cur = []
        cur.append(s)
    if cur:
        out.append(" ".join(cur))
    return out


def _is_metadata_line(text: str) -> bool:
    return bool(VERSION.search(text)) and ("owner" in text.lower() or "|" in text) and len(text) < 160


def _find_version(text: str) -> str | None:
    m = VERSION.search(text)
    return m.group(1) if m else None


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _stem(filename: str) -> str:
    return re.sub(r"\.[^.]+$", "", filename.rsplit("/", 1)[-1])
