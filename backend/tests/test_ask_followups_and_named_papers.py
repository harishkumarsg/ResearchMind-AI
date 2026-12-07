"""
/ask-stream: which questions are follow-ups, and questions that name a paper.

Three questions asked in production on 7 Dec 2026 went wrong:

1. "Which datasets do these papers use to evaluate their methods?" was
   answered from one paper. "these" and "use" made it a follow-up, and a
   follow-up is locked to the paper of the previous turn.
2. "How do EIAD and Reason-IAD differ in how they explain the defects they
   detect?", asked a second time, was a follow-up through "they": locked
   to one paper, and the answer reused a [Page 10] label from the previous
   answer that no passage this turn carried.
3. "What problem does the ETASR paper solve?" got "I could not find that
   information": passages are labelled only "[Page N]", so nothing tied
   them to ETASR_18859.pdf.

Fixed here: the follow-up words count only in a short question, a question
about several papers or the whole library is never a follow-up, a question
that names a paper by file name is narrowed to it, and the prompt tells
the model never to cite from the conversation history.

Fully mocked: no real Voyage, Qdrant or Groq call is made in this file.
"""
import os
import sys
import unittest
import uuid

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

from qdrant_client.models import MatchAny, MatchValue  # noqa: E402

from app.api.ask_stream import (  # noqa: E402
    SYSTEM_PROMPT,
    is_follow_up_question,
    is_library_wide_question,
    tokenize_question,
)
from app.services.chat_store import set_current_paper  # noqa: E402
from app.services.named_papers import name_parts, named_paper_ids  # noqa: E402
from tests.test_e2_multi_paper_retrieval import (  # noqa: E402
    PAPER_A_ID,
    PAPER_B_ID,
    USER_A,
    MultiPaperTestCase,
    _hit,
)

ETASR_ID = "33333333-3333-4333-8333-333333333333"

DATASETS_QUESTION = "Which datasets do these papers use to evaluate their methods?"
EIAD_QUESTION = "How do EIAD and Reason-IAD differ in how they explain the defects they detect?"
ETASR_QUESTION = "What problem does the ETASR paper solve?"

# The five papers of the retrieval eval set, by their real file names.
EVAL_PAPERS = [
    ("p2503", "2503.14162v2.pdf"),
    ("p2602", "2602.09850v2.pdf"),
    ("p2603", "2603.27179v1.pdf"),
    ("petasr", "ETASR_18859.pdf"),
    ("pssrn", "ssrn-5745634.pdf"),
]


def named(question, papers=EVAL_PAPERS):
    return named_paper_ids(tokenize_question(question), papers)


class TestFollowUpDetection(unittest.TestCase):
    def test_the_three_production_questions_are_not_follow_ups(self):
        for question in (DATASETS_QUESTION, EIAD_QUESTION, ETASR_QUESTION):
            with self.subTest(question=question):
                self.assertFalse(is_follow_up_question(question))

    def test_follow_up_words_do_not_count_in_a_full_question(self):
        for question in (
            "Which dataset is the largest one used for anomaly detection benchmarks?",
            "What accuracy and performance do the reported anomaly detectors reach overall?",
        ):
            with self.subTest(question=question):
                self.assertFalse(is_follow_up_question(question))

    def test_short_questions_still_follow_up(self):
        for question in (
            "What dataset is used?",
            "and why?",
            "what are the limitations?",
            "what algorithm does it use?",
        ):
            with self.subTest(question=question):
                self.assertTrue(is_follow_up_question(question))

    def test_back_references_count_at_any_length(self):
        for question in (
            "Does it beat PatchCore on VisA in the experiments the authors report?",
            "Does this method need pixel-level labels at any stage of its training?",
            "Tell me more about the localisation module and how it is trained",
            "What about the results on the second benchmark they evaluate on?",
        ):
            with self.subTest(question=question):
                self.assertTrue(is_follow_up_question(question))

    def test_a_question_about_several_papers_is_never_a_follow_up(self):
        for question in (
            "What do these papers say about it?",
            "Summarize each paper",
            "summarise every document in my library",
            "Compare all papers on accuracy",
        ):
            with self.subTest(question=question):
                self.assertTrue(is_library_wide_question(question))
                self.assertFalse(is_follow_up_question(question))

    def test_one_paper_is_not_library_wide(self):
        self.assertFalse(is_library_wide_question("Summarize the paper"))
        self.assertFalse(is_library_wide_question("What does this paper propose?"))


class TestNamedPapers(unittest.TestCase):
    def test_name_parts_of_the_eval_file_names(self):
        self.assertEqual(name_parts("ETASR_18859.pdf"), ({"18859"}, {"etasr"}))
        self.assertEqual(name_parts("2503.14162v2.pdf"), ({"2503", "14162v2"}, frozenset()))
        self.assertEqual(name_parts("ssrn-5745634.pdf"), ({"5745634"}, {"ssrn"}))

    def test_a_word_from_the_file_name_followed_by_paper(self):
        self.assertEqual(named(ETASR_QUESTION), ["petasr"])
        self.assertEqual(named("What does the ssrn preprint propose?"), ["pssrn"])

    def test_an_identifier_anywhere_in_the_question(self):
        self.assertEqual(named("What does 2503.14162v2 propose?"), ["p2503"])
        self.assertEqual(named("Summarise 18859 for me"), ["petasr"])

    def test_two_named_papers(self):
        self.assertEqual(named("Compare the ssrn paper with 2602.09850v2"), ["p2602", "pssrn"])

    def test_questions_that_name_no_paper(self):
        for question in (EIAD_QUESTION, DATASETS_QUESTION, "What is ETASR about?"):
            with self.subTest(question=question):
                self.assertEqual(named(question), [])

    def test_ordinary_words_and_years_in_file_names_do_not_match(self):
        papers = [("attn", "attention_is_all_you_need.pdf"), ("survey", "survey_2025.pdf")]
        self.assertEqual(named("How does attention work in transformers?", papers), [])
        self.assertEqual(named("What did work from 2025 find?", papers), [])
        self.assertEqual(named("What does the attention paper propose?", papers), ["attn"])

    def test_generic_words_never_name_a_paper(self):
        papers = [("draft", "final_draft.pdf")]
        self.assertEqual(named("What does the final paper conclude?", papers), [])


class NamedPaperAskTestCase(MultiPaperTestCase):
    def setUp(self):
        super().setUp()
        from app.db.models import Paper

        with self.factory() as db:
            db.add(
                Paper(
                    id=uuid.UUID(ETASR_ID),
                    owner_id=uuid.UUID(USER_A),
                    title="ETASR_18859.pdf",
                    content_hash="e" * 64,
                    storage_path=f"{USER_A}/{ETASR_ID}/original.pdf",
                    file_size_bytes=1024,
                    status="indexed",
                )
            )
            db.commit()

    def paper_conditions(self, qdrant):
        query_filter = qdrant.query_points.call_args.kwargs["query_filter"]
        keys = [c.key for c in query_filter.must]
        self.assertIn("owner_id", keys)  # never replaced, only narrowed
        return [c.match for c in query_filter.must if c.key == "paper_id"]

    def prime_and_point_at_paper_a(self):
        """One ordinary turn, then the session points at Paper A, as it does
        after an answer drawn from Paper A."""
        self.run_ask([_hit("seed", 1, "seed turn")], question="what is the research about?")
        set_current_paper(USER_A, uuid.UUID(PAPER_A_ID))

    def two_paper_hits(self):
        return [
            _hit("a1", 1, "Paper A uses MVTec AD."),
            _hit("b1", 1, "Paper B uses VisA.", paper="Paper B", paper_id=PAPER_B_ID),
        ]


class TestNamedPaperScope(NamedPaperAskTestCase):
    def test_a_named_paper_narrows_retrieval_to_it(self):
        hits = [_hit("e1", 1, "ETASR text", paper="ETASR_18859.pdf", paper_id=ETASR_ID)]

        _, citations, _, qdrant = self.run_ask(hits, question=ETASR_QUESTION)

        self.assertEqual(self.paper_conditions(qdrant), [MatchAny(any=[ETASR_ID])])
        self.assertEqual(self.papers_in(citations), ["ETASR_18859.pdf"])

    def test_a_question_naming_no_paper_is_not_narrowed(self):
        _, _, _, qdrant = self.run_ask(self.two_paper_hits(), question=EIAD_QUESTION)

        self.assertEqual(self.paper_conditions(qdrant), [])

    def test_the_paper_page_scope_wins_over_a_name(self):
        hits = [_hit("a1", 1, "Paper A text")]

        _, _, _, qdrant = self.run_ask(
            hits, question=ETASR_QUESTION, params={"paper_id": PAPER_A_ID}
        )

        self.assertEqual(self.paper_conditions(qdrant), [MatchValue(value=PAPER_A_ID)])

    def test_another_owners_paper_is_never_named(self):
        from app.db.models import Paper

        other_id = "44444444-4444-4444-8444-444444444444"
        with self.factory() as db:
            db.add(
                Paper(
                    id=uuid.UUID(other_id),
                    owner_id=uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
                    title="secret_77777.pdf",
                    content_hash="s" * 64,
                    storage_path=f"x/{other_id}/original.pdf",
                    file_size_bytes=1024,
                    status="indexed",
                )
            )
            db.commit()

        _, _, _, qdrant = self.run_ask(self.two_paper_hits(), question="What does 77777 say?")

        self.assertEqual(self.paper_conditions(qdrant), [])


class TestProductionQuestionsAreNotLocked(NamedPaperAskTestCase):
    """With history and a session pointing at Paper A, these used to be
    follow-ups locked to Paper A, dropping Paper B's evidence."""

    def test_the_datasets_question_keeps_both_papers(self):
        self.prime_and_point_at_paper_a()

        _, citations, _, _ = self.run_ask(self.two_paper_hits(), question=DATASETS_QUESTION)

        self.assertEqual(sorted(set(self.papers_in(citations))), ["Paper A", "Paper B"])

    def test_the_eiad_question_keeps_both_papers(self):
        self.prime_and_point_at_paper_a()

        _, citations, _, _ = self.run_ask(self.two_paper_hits(), question=EIAD_QUESTION)

        self.assertEqual(sorted(set(self.papers_in(citations))), ["Paper A", "Paper B"])

    def test_a_real_follow_up_is_still_locked(self):
        self.prime_and_point_at_paper_a()

        _, citations, _, _ = self.run_ask(self.two_paper_hits(), question="what dataset does it use?")

        self.assertEqual(self.papers_in(citations), ["Paper A"])


class TestHistoryIsNotASource(unittest.TestCase):
    def test_the_prompt_forbids_citing_from_the_history(self):
        self.assertIn("Never take facts or [Page N] labels from it", SYSTEM_PROMPT)
        self.assertIn("cite only labels that appear in the Current Retrieved Context", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
