import re


# ---------------------------------------
# ABSTRACT
# ---------------------------------------

def extract_abstract(text):

    match = re.search(
        r"abstract\s*(.*?)(keywords|index terms)",
        text,
        re.IGNORECASE | re.DOTALL
    )

    if match:

        abstract = match.group(1)

        abstract = re.sub(
            r"\s+",
            " ",
            abstract
        )

        return abstract[:2500]

    return ""


# ---------------------------------------
# KEYWORDS
# ---------------------------------------

#: Longest keyword string kept. Longer lists are cut at a term boundary.
KEYWORDS_MAX_CHARS = 500

#: Continuation lines read after the heading line, at most.
_KEYWORDS_MAX_LINES = 6

#: A keywords heading at the start of a line: "Keywords:", "Key words -",
#: "Keywords-...", "Index Terms—...". Anchored to a line start, so the word
#: "keywords" inside a sentence is never taken for the heading.
_KEYWORDS_HEADING = re.compile(
    r"^[ \t]*(?:key[ \t]*words|index[ \t]+terms)\b[ \t]*[:.\-\u2013\u2014]?[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)

#: A section heading that ends the keyword list: "I.", "I. INTRODUCTION",
#: "1 Introduction", "1.2 Setup", "Introduction".
_SECTION_HEADING = re.compile(
    r"^(?:(?:[IVX]+|\d+(?:\.\d+)*)\.?(?:\s+[A-Z][^,;]{0,60})?|introduction)$",
    re.IGNORECASE,
)

_TERM_SEPARATORS = re.compile(r"[,;\u00b7\u2022]")


def _join_wrapped(parts):
    """Joins wrapped lines. A line that ends in a hyphen was broken there:
    the hyphen stays before a capital ("Vision-" + "Language Model" gives
    "Vision-Language Model") and is dropped before a lowercase letter
    ("detec-" + "tion" gives "detection")."""
    joined = ""
    for part in parts:
        if not joined:
            joined = part
        elif joined.endswith("-") and not joined.endswith(" -"):
            joined = joined + part if part[:1].isupper() else joined[:-1] + part
        else:
            joined = f"{joined} {part}"
    return joined


def _cut_at_term_boundary(text, limit):
    """At most limit characters, never ending inside a word: cut after the
    last whole term, or failing that the last whole word."""
    if len(text) <= limit:
        return text
    if text[limit] in ",; ":
        return text[:limit].rstrip(" ,;")
    head = text[:limit]
    cut = max(head.rfind(","), head.rfind(";"))
    if cut <= 0:
        cut = head.rfind(" ")
    return (head[:cut] if cut > 0 else head).rstrip(" ,;")


def extract_keywords(text):
    """The paper's keyword list, from a "Keywords" or "Index Terms" heading.

    The list is read past the end of the heading's line, since PDFs wrap it,
    and stops at a blank line, a section heading, or a line that does not
    continue the list (a continuation follows a line ending in a separator
    or hyphen, or itself contains separators)."""
    match = _KEYWORDS_HEADING.search(text)
    if not match:
        return ""

    lines = text[match.end():].split("\n")
    parts = [lines[0].strip()]
    for line in lines[1:1 + _KEYWORDS_MAX_LINES]:
        line = line.strip()
        previous = parts[-1]
        if not line or _SECTION_HEADING.match(line):
            if previous:
                break
            continue
        if not previous:
            parts[-1] = line  # heading on a line of its own
            continue
        if previous.endswith("."):
            break
        if previous.endswith((",", ";", "-")) or _TERM_SEPARATORS.search(line):
            parts.append(line)
            continue
        break

    keywords = re.sub(r"\s+", " ", _join_wrapped([p for p in parts if p])).strip()
    keywords = keywords.rstrip(" ,;.")
    return _cut_at_term_boundary(keywords, KEYWORDS_MAX_CHARS)


# ---------------------------------------
# AUTHORS
# ---------------------------------------

UNKNOWN_AUTHORS = "Unknown Authors"

#: Longest author string kept. Longer lists are cut after a whole name.
AUTHORS_MAX_CHARS = 500

#: Lines searched when no Abstract heading ends the front matter sooner.
_FRONT_MATTER_LINES = 80

_FRONT_MATTER_END = re.compile(
    r"^\s*(?:abstract\b|key\s*words\b|index\s+terms\b|(?:1|I)\.?\s+introduction\b)",
    re.IGNORECASE,
)

#: "Authors: ...", "Author names:", "By: ...".
_AUTHOR_LABEL = re.compile(r"^\s*(?:authors?(?:\s+names?)?|by)\s*:\s*(.*)$", re.IGNORECASE)

#: Words that put a line outside the author list: affiliations, journal
#: furniture and section names.
_NOT_AN_AUTHOR_LINE = re.compile(
    r"\b(?:department|dept|universit\w*|college|school|faculty|institute|laboratory|"
    r"lab|centre|center|academy|research|technology|engineering|abstract|keywords|"
    r"index\s+terms|received|accepted|revised|published|copyright|license|licensed|"
    r"preprint|journal|proceedings|conference|vol|doi|arxiv|correspond\w*|et\s+al)\b",
    re.IGNORECASE,
)

#: Affiliation and note markers stuck to the end of a name: "Zhang1",
#: "Liu1,2*", "Fu1,†", "Huang1∗".
_MARKERS = "*\u2020\u2021\u2217\u22c6\u00a7\u00b6#"
_ATTACHED_MARKERS = re.compile(rf"(?<=[^\W\d_])[\d{_MARKERS}]+(?:,[\d{_MARKERS}]+)*")

_NAME_SPLIT = re.compile(r",|;|\s+and\s+|\s*&\s*|\s{3,}")

#: Lowercase name particles: "Ludwig van Beethoven", "Maria de la Cruz".
_PARTICLES = frozenset(
    "de da di del della der den van von la le du dos das bin binti al el y".split()
)

#: Capitalised words common in paper titles and front matter and rare as
#: names, so a short title line ("Anomaly Detection Survey") is not taken
#: for a name.
_TITLE_WORDS = frozenset(
    """anomaly detection learning model models network networks language vision
    approach analysis framework system systems method methods data neural
    segmentation classification recognition survey review towards toward via
    using based large multimodal multi-modal explainable industrial reasoning
    supervision image images modeling modelling inspection manufacturing title
    information author authors introduction localization transformer
    transformers generation retrieval benchmark dataset""".split()
)

_NAME_WORD = re.compile(r"^[^\W\d_](?:[^\W\d_]|[.'\u2019-](?=[^\W\d_]))*\.?$")


def _is_person_name(piece):
    words = piece.split()
    core = [w for w in words if w not in _PARTICLES]
    if not 2 <= len(core) <= 4 or len(words) > 6:
        return False
    return all(
        w[0].isupper() and _NAME_WORD.match(w) and w.lower() not in _TITLE_WORDS
        for w in core
    )


def _clean_piece(piece):
    piece = piece.strip().strip(".").strip()
    piece = piece.strip(_MARKERS + " ")
    # Lettered affiliation markers written as separate tokens: "Wahid a".
    return re.sub(r"(?:\s+[a-z])+$", "", piece).strip()


def _names_in_line(line):
    """The names on one line if every part of it is a name, else []."""
    line = _ATTACHED_MARKERS.sub(",", line)
    pieces = [_clean_piece(p) for p in _NAME_SPLIT.split(line)]
    pieces = [p for p in pieces if p]
    if not pieces or not all(_is_person_name(p) for p in pieces):
        return []
    return pieces


def _could_hold_names(line):
    return not (
        ":" in line
        or "@" in line
        or "http" in line.lower()
        or "www." in line.lower()
        or _NOT_AN_AUTHOR_LINE.search(line)
    )


def _format_authors(names):
    seen = set()
    unique = []
    for name in names:
        if name.lower() not in seen:
            seen.add(name.lower())
            unique.append(name)
    out = ""
    for name in unique:
        candidate = f"{out}, {name}" if out else name
        if len(candidate) > AUTHORS_MAX_CHARS:
            break
        out = candidate
    return out


def extract_authors(text):
    """The author names from a paper's front matter, joined with ", ".

    Front matter is everything before the Abstract (or Keywords, or the
    Introduction heading). An explicit "Authors:" label wins. Otherwise
    every line made only of person names is collected, so names given one
    per line or separated by affiliation lines are all kept. The title is
    skipped: the first line is never taken, a line continuing a hyphenated
    one is part of the title, and title-like lines fail the name test
    (colons, lowercase words, more than four words per name, common title
    words). Affiliation markers ("Zhang1", "Liu1,2*", "Wahid a") are
    removed. Returns "Unknown Authors" when no name is found."""
    lines = [line.strip() for line in text.split("\n")[:_FRONT_MATTER_LINES]]
    end = next(
        (i for i, line in enumerate(lines) if _FRONT_MATTER_END.match(line)),
        len(lines),
    )
    front = lines[:end]

    for i, line in enumerate(front):
        label = _AUTHOR_LABEL.match(line)
        if not label:
            continue
        value = label.group(1).strip()
        if not value:
            value = next((nxt for nxt in front[i + 1:] if nxt), "")
        names = _names_in_line(value)
        if names:
            return _format_authors(names)

    names = []
    seen_first = False
    previous = ""
    for line in front:
        if not line:
            continue
        continues_title = previous.endswith("-")
        previous = line
        if not seen_first:
            seen_first = True  # the first line is the title or a page header
            continue
        if continues_title or not _could_hold_names(line):
            continue
        names.extend(_names_in_line(line))

    return _format_authors(names) if names else UNKNOWN_AUTHORS
