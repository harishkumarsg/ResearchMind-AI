"""
Which of the owner's papers a question names by file name.

Passages reach the model labelled only "[Page N]", so a question such as
"What problem does the ETASR paper solve?" could not be answered even
when the paper was indexed: nothing told the model which passages came
from ETASR_18859.pdf, and the passages that semantic search ranked
highest could come from other papers entirely. When a question names a
paper, /ask-stream now narrows retrieval to it, the same way the paper
page's Ask panel does with an explicit paper_id.

A file name names a paper only through its distinctive parts, so an
ordinary question never matches by accident:

- an identifier: a token of four or more characters holding a digit
  ("18859", "2503", "14162v2", "5745634"), except a four-digit year;
- a word from the file name directly followed by "paper", "pdf",
  "article", "study", "preprint" or "manuscript" in the question
  ("the ETASR paper", "the ssrn preprint"). A file called
  attention_is_all_you_need.pdf is therefore not named by "how does
  attention work?".

Only indexed papers of the verified owner are candidates, read under that
owner's identity (session_scope binds it, so RLS applies), so the result
can only narrow retrieval within the owner's own library.
"""
import re
import uuid
from typing import Iterable, List, Sequence, Tuple

from app.db.models import Paper
from app.db.session import session_scope

#: The question token that must directly follow a name word.
PAPER_NOUNS = frozenset({"paper", "pdf", "article", "study", "preprint", "manuscript"})

#: Name words too common to identify a paper.
GENERIC_NAME_WORDS = frozenset(
    {
        "paper", "papers", "pdf", "final", "draft", "main", "article", "manuscript",
        "preprint", "arxiv", "version", "copy", "new", "the", "and", "for", "with",
        "full", "text", "camera", "ready", "submission", "accepted", "revised",
    }
)

_TOKEN = re.compile(r"[a-z0-9]+")
_PDF_SUFFIX = re.compile(r"\.pdf$", re.IGNORECASE)


def _is_year(token: str) -> bool:
    return len(token) == 4 and token.isdigit() and 1900 <= int(token) <= 2099


def name_parts(title: str) -> Tuple[frozenset, frozenset]:
    """(identifiers, words) taken from a paper's file name."""
    tokens = _TOKEN.findall(_PDF_SUFFIX.sub("", title or "").lower())
    identifiers = frozenset(
        t for t in tokens
        if len(t) >= 4 and any(c.isdigit() for c in t) and not _is_year(t)
    )
    words = frozenset(
        t for t in tokens
        if t.isalpha() and len(t) >= 3 and t not in GENERIC_NAME_WORDS
    )
    return identifiers, words


def named_paper_ids(question_tokens: Sequence[str], papers: Iterable[Tuple[str, str]]) -> List[str]:
    """Ids of the papers, given as (id, title), that the question names.

    question_tokens are the question's lowercase tokens, in order.
    """
    tokens = list(question_tokens)
    token_set = set(tokens)
    followed_by_noun = {
        word for word, nxt in zip(tokens, tokens[1:]) if nxt in PAPER_NOUNS
    }
    named = []
    for paper_id, title in papers:
        identifiers, words = name_parts(title)
        if identifiers & token_set or words & followed_by_noun:
            named.append(paper_id)
    return named


def indexed_papers(owner_id: str) -> List[Tuple[str, str]]:
    """This owner's indexed papers as (id, title)."""
    owner_uuid = uuid.UUID(owner_id)
    with session_scope(owner_id) as db:
        rows = (
            db.query(Paper.id, Paper.title)
            .filter(Paper.owner_id == owner_uuid, Paper.status == "indexed")
            .all()
        )
    return [(str(row.id), row.title) for row in rows]
