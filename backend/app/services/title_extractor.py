"""
The title a person recognises a paper by, read from the PDF itself.

papers.title holds the uploaded file name, and several features depend
on it staying that way: duplicate handling, the passage labels stored in
Qdrant, and named-paper questions ("in the 2503.14162 paper ..."). The
title found here is stored separately, in papers.display_title
(migration 0008), and is only ever shown, never used as an identity.

How the title is found, cheapest and most reliable first:

  1. Page typography. A paper's title is set in the largest type on
     its first page, in one to four lines near the top. Rotated text is
     skipped (arXiv prints its identifier sideways down the margin), and
     the largest type must stand out from the body text, so a page set
     in one size yields nothing rather than a paragraph. When page 1 is
     a cover sheet (SSRN's "Title Page", for one) and yields nothing,
     and the metadata has no usable title either, the top of page 2 is
     read the same way.
  2. The PDF's own Title metadata, when it looks like a real title.
     It is often empty or left over from a template ("Microsoft Word -
     draft3.docx"), so it is a fallback, never the first choice.

Anything that fails the checks returns None, and the caller keeps showing
the file name. At most the first two pages are read: nothing else is
parsed, nothing is embedded, and no provider is called.
"""
import re
from typing import Optional

import pymupdf

#: Longest title kept. Real titles are far shorter; anything longer is a
#: paragraph that happened to be set large.
MAX_TITLE_CHARS = 300

_MIN_TITLE_CHARS = 8
_MAX_TITLE_LINES = 4

#: The title must sit in the upper part of page 1, and nearer the top
#: of page 2 when a cover sheet came first.
_TOP_FRACTION = 0.6
_COVER_NEXT_TOP_FRACTION = 0.4

#: The title's type must be at least this much larger than the page's
#: typical line, so a page set in one size yields nothing.
_MIN_SIZE_RATIO = 1.15

#: Lines whose type is within this many points of the largest belong to
#: the same title.
_SIZE_TOLERANCE = 0.6

#: Pages read for typography: page 1, then page 2 after a cover sheet.
_PAGES_TRIED = 2

#: A gap between two characters wider than this fraction of the type size
#: is a word space. Some PDFs position words without space characters, so
#: spaces are rebuilt from the gaps rather than trusted to be present.
_WORD_GAP = 0.15

#: Footnote and affiliation marks that trail a title line.
_TRAILING_MARKS = "*∗†‡§¶#0123456789,; "

#: Whole lines that are set large but are never a paper's title.
_GENERIC_LINES = {
    "abstract",
    "article",
    "research article",
    "original article",
    "original research",
    "original paper",
    "research paper",
    "review",
    "review article",
    "letter",
    "short paper",
    "full paper",
    "technical report",
    "preprint",
    "open access",
    "editorial",
    "contents",
    "title page",
    "cover page",
    "preprint not peer reviewed",
}

#: Typographic ligatures some PDFs store as single characters.
_LIGATURES = str.maketrans(
    {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}
)

#: Metadata titles that are file names or tool defaults, not titles.
_JUNK_METADATA = re.compile(
    r"microsoft (word|powerpoint)|\.(docx?|pdf|tex|dvi|ps)\b|^untitled\b|"
    r"^title\b|^arxiv\b|^doi\b|^manuscript\b|^paper\b|[\\/]",
    re.IGNORECASE,
)


def extract_display_title(pdf_bytes: bytes) -> Optional[str]:
    """The paper's title, or None when none can be found with confidence.

    Never raises: a PDF this cannot read simply has no display title.
    """
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return None
    try:
        if document.page_count < 1:
            return None
        first = _title_from_page(document[0], top_fraction=_TOP_FRACTION)
        if first:
            return first
        from_metadata = _title_from_metadata(document.metadata or {})
        if from_metadata:
            return from_metadata
        if document.page_count >= _PAGES_TRIED:
            # Only now page 2, and only its upper part: after a cover
            # sheet the title opens the page, while lower down a large
            # line is more likely a figure label or heading.
            return _title_from_page(document[1], top_fraction=_COVER_NEXT_TOP_FRACTION)
        return None
    except Exception:
        return None
    finally:
        document.close()


def _title_from_page(page, top_fraction: float) -> Optional[str]:
    page_height = page.rect.height
    segments = []
    for block in page.get_text("rawdict").get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            direction = line.get("dir", (1, 0))
            if abs(direction[1]) > 0.01 or direction[0] <= 0:
                continue  # rotated, such as arXiv's sideways identifier
            spans = line.get("spans", [])
            text = _line_text(spans)
            if _letter_count(text) < 2:
                continue
            size = max(
                (s.get("size", 0) for s in spans if _letter_count(_span_chars(s)) > 0),
                default=0,
            )
            left, top, _, bottom = line["bbox"]
            segments.append(
                {"text": text, "size": size, "top": top, "bottom": bottom, "left": left}
            )

    lines = _rows(segments)
    if not lines:
        return None

    sizes = sorted(line["size"] for line in lines)
    typical = sizes[len(sizes) // 2]

    upper = [line for line in lines if line["top"] < page_height * top_fraction]
    candidates = [line for line in upper if _letter_count(line["text"]) >= 4]
    if not candidates:
        return None
    largest = max(line["size"] for line in candidates)
    if largest < typical * _MIN_SIZE_RATIO:
        return None

    title_lines = sorted(
        (line for line in upper if line["size"] >= largest - _SIZE_TOLERANCE),
        key=lambda line: line["top"],
    )
    # Keep the first run of title-sized lines that sit close together; a
    # second large line further down is a section heading, not the title.
    group = [title_lines[0]]
    for line in title_lines[1:]:
        if line["top"] - group[-1]["bottom"] > largest * 1.5:
            break
        group.append(line)
    if len(group) > _MAX_TITLE_LINES:
        return None

    return _clean([line["text"] for line in group])


def _rows(segments: list) -> list:
    """Pieces of text that share a baseline, joined into one visual line.

    Some PDFs store every word as its own line, which would make a
    two-line title look like eleven.
    """
    rows = []
    for segment in sorted(segments, key=lambda s: (s["top"], s["left"])):
        if rows:
            row = rows[-1]
            tolerance = 0.3 * max(row["size"], segment["size"], 1)
            if abs(segment["top"] - row["top"]) <= tolerance:
                row["parts"].append(segment)
                row["size"] = max(row["size"], segment["size"])
                row["bottom"] = max(row["bottom"], segment["bottom"])
                continue
        rows.append(
            {
                "parts": [segment],
                "size": segment["size"],
                "top": segment["top"],
                "bottom": segment["bottom"],
            }
        )
    for row in rows:
        row["text"] = " ".join(
            part["text"] for part in sorted(row.pop("parts"), key=lambda p: p["left"])
        )
    return rows


def _span_chars(span: dict) -> str:
    return "".join(ch.get("c", "") for ch in span.get("chars", []))


def _line_text(spans: list) -> str:
    """A line's text with word spaces rebuilt from the gaps between
    characters, so "EIAD:Explainable" set without space characters reads
    "EIAD: Explainable"."""
    out = []
    previous_right = None
    for span in spans:
        size = span.get("size", 0) or 0
        for ch in span.get("chars", []):
            c = ch.get("c", "")
            left, right = ch["bbox"][0], ch["bbox"][2]
            if (
                previous_right is not None
                and c != " "
                and out
                and out[-1] != " "
                and left - previous_right > _WORD_GAP * size
            ):
                out.append(" ")
            out.append(c)
            previous_right = right
    return " ".join("".join(out).split())


def _title_from_metadata(metadata: dict) -> Optional[str]:
    raw = (metadata.get("title") or "").strip()
    if not raw or _JUNK_METADATA.search(raw):
        return None
    return _clean([raw])


def _clean(lines: list) -> Optional[str]:
    text = ""
    for line in lines:
        line = line.strip()
        if not text:
            text = line
        elif text.endswith("-"):
            text += line  # a compound split across lines keeps its hyphen
        else:
            text += " " + line
    text = " ".join(text.translate(_LIGATURES).split()).rstrip(_TRAILING_MARKS).strip()

    if len(text) < _MIN_TITLE_CHARS or len(text) > MAX_TITLE_CHARS:
        return None
    if len(text.split()) < 2:
        return None
    if text.lower().rstrip(".:") in _GENERIC_LINES:
        return None
    if _letter_count(text) < len(text) * 0.5:
        return None
    return text


def _letter_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())
