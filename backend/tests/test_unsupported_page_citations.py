"""
An answer must not point the reader at a page it never read.

On 8 Dec 2026 a paper-page answer in production cited 【Page 4】【Page 8】,
while the four passages it was given came from pages 8, 3, 12 and 3.
Page 4 had no evidence card, and nothing said so: the reader would open
page 4 to "check the page" and find the answer was never based on it.

/ask-stream now reports such pages on the done frame as
`unsupported_pages`, without changing the answer text or the evidence:

  - a cited page that no supplied passage is on is reported;
  - pages that are supplied are never reported, cited or not;
  - every bracket form the `cited` flag accepts is checked the same way;
  - a refusal reports nothing;
  - the evidence set and the answer are exactly what they were before.

Fully mocked, through the real endpoint: no Voyage, Qdrant or Groq call.
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

from app.api.ask_stream import NO_ANSWER_RESPONSE, unsupported_cited_pages  # noqa: E402
from tests.test_phase2_ask_stream_evidence import AskStreamEvidenceTestCase, _hit  # noqa: E402


def _selected(*pages):
    pairs = []
    for page in pages:
        hit = MagicMock()
        hit.payload = {"page": page}
        pairs.append((hit, 0.5))
    return pairs


class TestUnsupportedCitedPages(unittest.TestCase):

    def test_a_cited_page_with_no_passage_is_reported(self):
        # The production case: cited 4 and 8, given 8, 3, 12, 3.
        self.assertEqual(unsupported_cited_pages({4, 8}, _selected(8, 3, 12, 3)), [4])

    def test_supplied_pages_are_never_reported(self):
        self.assertEqual(unsupported_cited_pages({8, 3}, _selected(8, 3, 12)), [])
        self.assertEqual(unsupported_cited_pages(set(), _selected(8, 3)), [])

    def test_several_are_reported_in_order(self):
        self.assertEqual(unsupported_cited_pages({9, 2, 4}, _selected(4)), [2, 9])

    def test_page_labels_stored_as_text_still_count_as_supplied(self):
        self.assertEqual(unsupported_cited_pages({4}, _selected("4")), [])

    def test_a_passage_without_a_usable_page_supplies_nothing(self):
        self.assertEqual(unsupported_cited_pages({4}, _selected("", None, "iv")), [4])

    def test_no_passages_means_every_cited_page_is_unsupported(self):
        self.assertEqual(unsupported_cited_pages({1, 4}, []), [1, 4])


class TestDoneFrameReportsUnsupportedPages(AskStreamEvidenceTestCase):

    def _done(self, hits, answer):
        with patch("app.api.ask_stream.encode_query", return_value=[0.1] * 1024), \
             patch("app.api.ask_stream.client") as mock_qdrant, \
             patch("app.api.ask_stream.rerank_results", side_effect=lambda q, r: r), \
             patch("app.api.ask_stream._groq_client") as mock_groq:
            mock_qdrant.query_points.return_value.points = hits
            mock_groq.chat.completions.create.return_value = iter(
                [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=answer))])]
            )
            resp = self.client.get("/ask-stream", params={"question": "what is this about?"})

        events = [
            json.loads(frame.strip()[len("data:"):].strip())
            for frame in resp.text.split("\n\n")
            if frame.strip().startswith("data:")
        ]
        done = [e for e in events if e.get("type") == "done"]
        self.assertEqual(len(done), 1, events)
        return events, done[0]

    def test_the_production_case(self):
        hits = [
            _hit("id-1", 8, 0, "Passage on page 8."),
            _hit("id-2", 3, 0, "Passage on page 3."),
            _hit("id-3", 12, 0, "Passage on page 12."),
            _hit("id-4", 3, 1, "Second passage on page 3."),
        ]
        answer = "It aggregates reasoning-token attention 【Page 4】【Page 8】."

        events, done = self._done(hits, answer)

        self.assertEqual(done["unsupported_pages"], [4])
        # Nothing else changes: the evidence stays the four passages given,
        # page 8 is cited, and the answer streamed exactly as written.
        self.assertEqual([c["page"] for c in done["citations"]], [8, 3, 12, 3])
        self.assertEqual([c["cited"] for c in done["citations"]], [True, False, False, False])
        streamed = "".join(e["text"] for e in events if e.get("type") == "token")
        self.assertEqual(streamed, answer)

    def test_a_fully_supported_answer_reports_nothing(self):
        hits = [_hit("id-1", 6, 0, "One."), _hit("id-2", 7, 0, "Two.")]

        _, done = self._done(hits, "X [Page 6] and Y (Page 7).")

        self.assertEqual(done["unsupported_pages"], [])

    def test_every_bracket_form_is_checked(self):
        hits = [_hit("id-1", 6, 0, "One.")]

        _, done = self._done(hits, "A [Page 2], B 【Page 3】, C (Page 5), D [ Page  6 ].")

        self.assertEqual(done["unsupported_pages"], [2, 3, 5])

    def test_a_bare_page_mention_is_not_a_citation(self):
        hits = [_hit("id-1", 6, 0, "One.")]

        _, done = self._done(hits, "The text on Page 9 is mentioned, cited as [Page 6].")

        self.assertEqual(done["unsupported_pages"], [])

    def test_a_refusal_reports_nothing(self):
        hits = [_hit("id-1", 6, 0, "Loosely related.")]

        _, done = self._done(hits, NO_ANSWER_RESPONSE)

        self.assertEqual(done["citations"], [])
        self.assertEqual(done["unsupported_pages"], [])

    def test_the_log_line_carries_a_count_only(self):
        hits = [_hit("id-1", 8, 0, "Passage on page 8.")]

        with self.assertLogs("app.api.ask_stream", level="INFO") as logs:
            self._done(hits, "Secret finding [Page 4] [Page 11].")

        lines = [line for line in logs.output if "absent from its passages" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("2 page(s)", lines[0])
        self.assertNotIn("Secret", lines[0])
        self.assertNotIn("4", lines[0].replace("2 page(s)", ""))


if __name__ == "__main__":
    unittest.main()
