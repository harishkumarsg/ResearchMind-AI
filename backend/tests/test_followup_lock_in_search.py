"""
/ask-stream: a follow-up searches inside the paper it follows up on.

In production on 7 Dec 2026, "What problem does the ETASR paper solve?"
was answered from ETASR_18859.pdf, and the follow-up "what dataset does it
use?" was then answered from 2603.27179v1.pdf. The follow-up lock was
applied only AFTER a library-wide search of SEARCH_LIMIT hits: none of
those came from ETASR, because another paper's dataset passages ranked
higher, so the lock matched nothing and fell back to the whole set.

The lock is now part of the search filter. Only when the locked paper has
no live hits at all (deleted, being re-indexed) does the search widen to
the whole library, which is what an unmatched lock always did.

The fake Qdrant here applies the paper_id filter and the limit the way
the real one does, so the tests reproduce the production ranking rather
than returning the same hits whatever the filter.

Fully mocked: no real Voyage, Qdrant or Groq call is made in this file.
"""
import json
import os
import sys
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

from qdrant_client.models import MatchAny, MatchValue  # noqa: E402

from app.api.ask_stream import SEARCH_LIMIT  # noqa: E402
from tests.test_ask_followups_and_named_papers import (  # noqa: E402
    ETASR_ID,
    ETASR_QUESTION,
    NamedPaperAskTestCase,
)
from tests.test_e2_multi_paper_retrieval import PAPER_B_ID, _groq_stream, _hit  # noqa: E402

FOLLOW_UP = "what dataset does it use?"


def _ranked_pool():
    """Paper B's dataset passages outrank ETASR's, which comes last."""
    pool = [
        _hit(f"b{i}", 6 + i, f"Paper B datasets passage {i}.", paper="Paper B",
             paper_id=PAPER_B_ID, chunk_id=i)
        for i in range(SEARCH_LIMIT)
    ]
    pool.append(
        _hit("e3", 3, "Experiments use the public DeepPCB dataset.",
             paper="ETASR_18859.pdf", paper_id=ETASR_ID)
    )
    return pool


class FakeQdrant:
    """Applies the paper_id condition and the limit, like Qdrant."""

    def __init__(self, pool):
        self.pool = pool
        self.filters = []

    def query_points(self, collection_name, query, query_filter, limit):
        self.filters.append(query_filter)
        hits = list(self.pool)
        for condition in query_filter.must:
            if condition.key != "paper_id":
                continue
            match = condition.match
            allowed = {match.value} if isinstance(match, MatchValue) else set(match.any)
            hits = [h for h in hits if h.payload["paper_id"] in allowed]
        return SimpleNamespace(points=hits[:limit])

    def paper_conditions(self, index):
        return [c.match for c in self.filters[index].must if c.key == "paper_id"]


class FollowUpLockTestCase(NamedPaperAskTestCase):
    def ask(self, question, pool, answer="Grounded answer [Page 3]."):
        fake = FakeQdrant(pool)
        with patch("app.api.ask_stream.encode_query", return_value=[0.1] * 1024), patch(
            "app.api.ask_stream.client", fake
        ), patch(
            "app.api.ask_stream.rerank_results", side_effect=lambda q, r: r
        ), patch(
            "app.api.ask_stream._groq_client"
        ) as groq:
            groq.chat.completions.create.return_value = _groq_stream(answer)
            resp = self.client.get("/ask-stream", params={"question": question})
        events = [
            json.loads(frame.strip()[len("data:"):])
            for frame in resp.text.split("\n\n")
            if frame.strip().startswith("data:")
        ]
        done = [e for e in events if e.get("type") == "done"]
        return (done[0]["citations"] if done else None), fake

    def set_etasr_status(self, status):
        from app.db.models import Paper

        with self.factory() as db:
            db.get(Paper, uuid.UUID(ETASR_ID)).status = status
            db.commit()


class TestFollowUpSearchesTheLockedPaper(FollowUpLockTestCase):
    def test_the_production_sequence_stays_on_etasr(self):
        citations, _ = self.ask(ETASR_QUESTION, _ranked_pool())
        self.assertEqual({c["paper"] for c in citations}, {"ETASR_18859.pdf"})

        citations, fake = self.ask(FOLLOW_UP, _ranked_pool())

        # Searched inside ETASR, owner condition kept, and answered from it.
        self.assertEqual(fake.paper_conditions(0), [MatchValue(value=ETASR_ID)])
        self.assertIn("owner_id", [c.key for c in fake.filters[0].must])
        self.assertEqual([c["paper"] for c in citations], ["ETASR_18859.pdf"])

    def test_a_new_question_is_not_locked(self):
        self.ask(ETASR_QUESTION, _ranked_pool())

        _, fake = self.ask(
            "Which datasets do these papers use to evaluate their methods?", _ranked_pool()
        )

        self.assertEqual(fake.paper_conditions(0), [])
        self.assertEqual(len(fake.filters), 1)

    def test_a_named_paper_wins_over_the_lock(self):
        self.ask(ETASR_QUESTION, _ranked_pool())

        # "it" would follow up, but the question names its own paper.
        _, fake = self.ask("Does it say what the ETASR paper concludes?", _ranked_pool())

        self.assertEqual(fake.paper_conditions(0), [MatchAny(any=[ETASR_ID])])


class TestLockFallsBackToTheLibrary(FollowUpLockTestCase):
    def test_no_hits_in_the_locked_paper(self):
        self.ask(ETASR_QUESTION, _ranked_pool())
        without_etasr = _ranked_pool()[:SEARCH_LIMIT]

        citations, fake = self.ask(FOLLOW_UP, without_etasr)

        self.assertEqual(len(fake.filters), 2)
        self.assertEqual(fake.paper_conditions(0), [MatchValue(value=ETASR_ID)])
        self.assertEqual(fake.paper_conditions(1), [])  # owner only
        self.assertEqual({c["paper"] for c in citations}, {"Paper B"})

    def test_the_locked_paper_is_no_longer_indexed(self):
        self.ask(ETASR_QUESTION, _ranked_pool())
        self.set_etasr_status("indexing")

        citations, fake = self.ask(FOLLOW_UP, _ranked_pool())

        # Its hits are not live evidence, so the library is searched.
        self.assertEqual(len(fake.filters), 2)
        self.assertEqual({c["paper"] for c in citations}, {"Paper B"})


if __name__ == "__main__":
    unittest.main()
