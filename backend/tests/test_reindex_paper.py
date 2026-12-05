"""
POST /papers/{paper_id}/reindex: re-index one already-indexed paper.

Before this route, a paper indexed under an older indexer kept its old
metadata and chunks until someone reset its row by SQL. The route re-runs
the normal indexer for one paper with the normal protocol:

  * owner-only, by id: another owner's id, an unknown id and a malformed
    one all get the same 404, and nothing is claimed or charged;
  * the lifecycle claim (app/services/paper_lifecycle.py): 'indexed' (or
    'failed') to 'indexing', confirmed before the vector writes, so a
    delete, an upload or another index run never interleaves with it;
  * the indexing slot before anything else, and one INDEX_RUN unit,
    charged immediately before the first embedding call;
  * a failure before any point was touched keeps the old index.

The lifecycle interleavings reuse test_paper_lifecycle_coordination's
harness (stepped Qdrant and Storage doubles, a file-backed SQLite, the real
routes); the slot and quota cases reuse test_e1_indexing_semaphore's.

Offline: no provider, Qdrant, Storage or Postgres is reached.
"""
import os
import sys
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

from app.api.index_document import (  # noqa: E402
    INDEXING_FAILED_DETAIL,
    REINDEX_BUSY_DETAILS,
    REINDEX_FAILED_DETAIL,
    REINDEX_KEPT_DETAIL,
    REINDEX_STILL_FAILED_DETAIL,
)
from app.core.indexing_slot import get_slot  # noqa: E402
from app.core.limits import QuotaExceeded  # noqa: E402
from app.db.models import Paper  # noqa: E402
from app.services import paper_lifecycle  # noqa: E402
from tests.test_e1_indexing_semaphore import (  # noqa: E402
    OWNER as QUOTA_OWNER,
    IndexingTestCase,
    fake_index_one_paper,
)
from tests.test_paper_lifecycle_coordination import (  # noqa: E402
    LEAKED_WORDS,
    OWNER_A,
    OWNER_B,
    ORIGIN,
    VECTORS_PER_PAPER,
    LifecycleTestCase,
)


class ReindexTestCase(LifecycleTestCase):

    def reindex(self, paper_id):
        return self.client.post(f"/papers/{paper_id}/reindex", headers={"Origin": ORIGIN})

    def point_ids(self, paper_id, owner_id=OWNER_A):
        return sorted(self.qdrant.ids_for(owner_id, paper_id))

    def assert_refused(self, resp, status_code, detail):
        self.assertEqual(resp.status_code, status_code, resp.text)
        self.assertEqual(resp.json(), {"detail": detail})


class TestReindexOnePaper(ReindexTestCase):

    def test_an_indexed_paper_is_reindexed_and_its_vectors_replaced(self):
        paper = self.seed(status="indexed")
        before = self.point_ids(paper)

        resp = self.reindex(paper)

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"status": "success", "paper_id": paper, "points": VECTORS_PER_PAPER})
        self.assertEqual(self.index_calls, [paper])
        row = self.row(paper)
        self.assertEqual((row.status, row.status_detail), ("indexed", None))
        after = self.point_ids(paper)
        self.assertEqual(len(after), VECTORS_PER_PAPER)
        self.assertFalse(set(before) & set(after), "old vectors were left beside the new ones")
        self.assert_no_orphans()

    def test_only_that_paper_is_touched(self):
        paper = self.seed(status="indexed")
        other = self.seed(status="indexed", title="other.pdf")
        pending = self.seed(status="uploaded", title="pending.pdf")
        other_points = self.point_ids(other)

        self.assertEqual(self.reindex(paper).status_code, 200)

        self.assertEqual(self.index_calls, [paper])
        self.assertEqual(self.point_ids(other), other_points)
        self.assertEqual(self.row(pending).status, "uploaded", "a pending paper was indexed too")

    def test_the_watermark_moves_forward(self):
        """papers.updated_at tells an analysis that its paper was re-indexed
        since (paper_evidence.reindexed_since)."""
        paper = self.seed(status="indexed")
        before = self.row(paper).updated_at

        self.assertEqual(self.reindex(paper).status_code, 200)

        self.assertGreater(self.row(paper).updated_at, before)

    def test_a_failed_paper_can_be_reindexed(self):
        paper = self.seed(status="failed", vectors=False, status_detail=INDEXING_FAILED_DETAIL)

        resp = self.reindex(paper)

        self.assertEqual(resp.status_code, 200, resp.text)
        row = self.row(paper)
        self.assertEqual((row.status, row.status_detail), ("indexed", None))
        self.assertEqual(len(self.point_ids(paper)), VECTORS_PER_PAPER)


class TestReindexIsOwnerOnly(ReindexTestCase):

    def test_another_owners_unknown_and_malformed_ids_get_the_same_404(self):
        theirs = self.seed(owner_id=OWNER_B, status="indexed")
        their_points = self.point_ids(theirs, OWNER_B)
        self.current_owner = OWNER_A

        for target in (theirs, str(uuid.uuid4()), "not-a-uuid"):
            with self.subTest(target=target):
                self.assert_refused(self.reindex(target), 404, "Paper not found")

        self.assertEqual(self.index_calls, [])
        row = self.row(theirs)
        self.assertEqual(row.status, "indexed")
        self.assertEqual(self.point_ids(theirs, OWNER_B), their_points)

    def test_the_owner_id_comes_from_the_token_not_the_request(self):
        theirs = self.seed(owner_id=OWNER_B, status="indexed")
        self.current_owner = OWNER_A

        resp = self.client.post(
            f"/papers/{theirs}/reindex?owner_id={OWNER_B}",
            json={"owner_id": OWNER_B},
            headers={"Origin": ORIGIN},
        )

        self.assert_refused(resp, 404, "Paper not found")
        self.assertEqual(self.index_calls, [])


class TestReindexRefusals(ReindexTestCase):

    def test_papers_not_at_rest_are_refused_and_left_alone(self):
        for status in ("uploaded", "uploading", "indexing", "deleting"):
            with self.subTest(status=status):
                paper = self.seed(status=status, vectors=False)
                before = self.row(paper)

                self.assert_refused(self.reindex(paper), 409, REINDEX_BUSY_DETAILS[status])

                after = self.row(paper)
                self.assertEqual((after.status, after.updated_at), (before.status, before.updated_at))
        self.assertEqual(self.index_calls, [])

    def test_refusals_are_json_with_cors(self):
        paper = self.seed(status="uploaded")

        resp = self.reindex(paper)

        self.assertEqual(resp.headers.get("access-control-allow-origin"), ORIGIN)
        self.assertEqual(resp.headers["content-type"], "application/json")


class TestReindexFailures(ReindexTestCase):

    def test_a_failure_before_any_write_keeps_the_old_index(self):
        # No PDF in Storage: the fetch, the run's first step, fails.
        paper = self.seed(status="indexed", vectors=True, pdf=False)
        before = self.point_ids(paper)

        resp = self.reindex(paper)

        self.assert_refused(resp, 502, REINDEX_KEPT_DETAIL)
        row = self.row(paper)
        self.assertEqual((row.status, row.status_detail), ("indexed", None))
        self.assertEqual(self.point_ids(paper), before)

    def test_a_failure_after_the_writes_began_marks_it_failed_and_retry_works(self):
        paper = self.seed(status="indexed")

        def qdrant_fails():
            raise RuntimeError("connection refused: https://cluster-1.eu.qdrant.io:6333, api-key rejected")

        self.steps.on(f"index:before_write:{paper}", qdrant_fails)

        resp = self.reindex(paper)

        self.assert_refused(resp, 502, REINDEX_FAILED_DETAIL)
        for word in LEAKED_WORDS:
            self.assertNotIn(word, resp.text.lower())
        row = self.row(paper)
        self.assertEqual((row.status, row.status_detail), ("failed", INDEXING_FAILED_DETAIL))

        retried = self.reindex(paper)

        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(self.row(paper).status, "indexed")
        self.assertEqual(len(self.point_ids(paper)), VECTORS_PER_PAPER)
        self.assert_no_orphans()

    def test_a_failed_paper_that_fails_again_before_writing_stays_failed(self):
        paper = self.seed(status="failed", vectors=False, pdf=False, status_detail="old")

        # It had no usable index, so the message does not say it keeps one.
        self.assert_refused(self.reindex(paper), 502, REINDEX_STILL_FAILED_DETAIL)

        row = self.row(paper)
        self.assertEqual((row.status, row.status_detail), ("failed", INDEXING_FAILED_DETAIL))


class TestReindexVersusOtherRequests(ReindexTestCase):

    def test_a_delete_during_a_reindex_is_refused_then_goes_through(self):
        for step in ("index:fetch", "index:embed", "index:before_write", "index:after_write"):
            with self.subTest(step=step):
                paper = self.seed(status="indexed")
                results = {}
                self.steps.on(f"{step}:{paper}", self.later(results, "delete", lambda p=paper: self.delete(p)))

                self.assertEqual(self.reindex(paper).status_code, 200)

                self.assert_busy(results["delete"], "indexing")
                self.assertEqual(self.row(paper).status, "indexed")
                self.assertEqual(self.delete(paper).status_code, 200)
                self.assert_gone(paper)
        self.assert_no_orphans()

    def test_a_delete_that_claims_first_means_no_work_and_a_404(self):
        paper = self.seed(status="indexed")
        results = {}
        self.steps.on(f"claim:indexing:{paper}", self.later(results, "delete", lambda: self.delete(paper)))

        resp = self.reindex(paper)

        self.assertEqual(results["delete"].status_code, 200, results["delete"].text)
        self.assert_refused(resp, 404, "Paper not found")
        self.assertEqual(self.index_calls, [])
        self.assert_gone(paper)
        self.assert_no_orphans()

    def test_two_reindexes_of_one_paper_run_once(self):
        paper = self.seed(status="indexed")
        results = {}
        self.steps.on(f"index:embed:{paper}", self.later(results, "second", lambda: self.reindex(paper)))

        first = self.reindex(paper)

        self.assertEqual(first.status_code, 200, first.text)
        self.assert_refused(results["second"], 409, REINDEX_BUSY_DETAILS["indexing"])
        self.assertEqual(self.index_calls, [paper])

    def test_index_document_does_not_pick_up_a_paper_being_reindexed(self):
        paper = self.seed(status="indexed")
        results = {}
        self.steps.on(f"index:embed:{paper}", self.later(results, "index", self.index))

        self.assertEqual(self.reindex(paper).status_code, 200)

        self.assertEqual(results["index"].json()["papers_found"], 0)
        self.assertEqual(self.index_calls, [paper])

    def test_a_stalled_reindex_whose_claim_was_taken_over_writes_nothing(self):
        paper = self.seed(status="indexed")
        results = {}

        def take_over():
            self.clock.advance(paper_lifecycle.INDEXING_LEASE + timedelta(seconds=1))
            results["delete"] = self.delete(paper)

        self.steps.on(f"index:embed:{paper}", take_over)

        resp = self.reindex(paper)

        self.assertEqual(results["delete"].status_code, 200, results["delete"].text)
        self.assert_refused(resp, 404, "Paper not found")
        self.assert_gone(paper)
        self.assert_no_orphans()

    def test_a_reindex_stalled_inside_its_write_window_removes_its_own_points(self):
        paper = self.seed(status="indexed")
        results = {}

        def take_over():
            self.clock.advance(paper_lifecycle.INDEXING_LEASE + timedelta(seconds=1))
            results["delete"] = self.delete(paper)

        self.steps.on(f"index:before_write:{paper}", take_over)

        resp = self.reindex(paper)

        self.assertEqual(results["delete"].status_code, 200, results["delete"].text)
        self.assert_refused(resp, 404, "Paper not found")
        self.assert_gone(paper)
        self.assert_no_orphans()


class TestReindexQuotaAndSlot(IndexingTestCase):
    """The normal index allowance and the single indexing slot."""

    def seed_indexed_paper(self):
        paper_id = uuid.uuid4()
        with self.factory() as db:
            db.add(
                Paper(
                    id=paper_id,
                    owner_id=uuid.UUID(QUOTA_OWNER),
                    title="paper.pdf",
                    content_hash="1" * 64,
                    storage_path=f"{QUOTA_OWNER}/{paper_id}/original.pdf",
                    file_size_bytes=1234,
                    status="indexed",
                )
            )
            db.commit()
        return str(paper_id)

    def status(self, paper_id):
        with self.factory() as db:
            return db.get(Paper, uuid.UUID(paper_id)).status

    def test_one_reindex_consumes_exactly_one_index_unit(self):
        paper = self.seed_indexed_paper()
        with patch("app.api.index_document.index_one_paper", side_effect=fake_index_one_paper(4)):
            resp = self.client.post(f"/papers/{paper}/reindex")

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self.usage(), 1)
        self.assertEqual(self.status(paper), "indexed")

    def test_exhausted_allowance_is_refused_before_any_work(self):
        paper = self.seed_indexed_paper()
        with patch.dict("os.environ", {"INDEX_QUOTA_PER_DAY": "1"}, clear=False):
            with patch("app.api.index_document.index_one_paper", side_effect=fake_index_one_paper()):
                self.assertEqual(self.client.post(f"/papers/{paper}/reindex").status_code, 200)
            with patch("app.api.index_document.index_one_paper") as work:
                resp = self.client.post(f"/papers/{paper}/reindex")

        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], "quota_exceeded")
        work.assert_not_called()
        self.assertEqual(self.usage(), 1)
        self.assertEqual(self.status(paper), "indexed")

    def test_allowance_taken_by_a_concurrent_request_keeps_the_old_index(self):
        """The pre-check passed, but the charge before the first embedding
        call is refused: nothing was embedded or written."""
        paper = self.seed_indexed_paper()
        refused = QuotaExceeded("Daily limit reached.", retry_after_seconds=60)
        with patch("app.api.index_document.charge_quota", side_effect=refused), \
             patch("app.api.index_document.index_one_paper", side_effect=fake_index_one_paper()):
            resp = self.client.post(f"/papers/{paper}/reindex")

        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], "quota_exceeded")
        self.assertEqual(self.status(paper), "indexed")

    def test_a_busy_slot_claims_and_spends_nothing(self):
        paper = self.seed_indexed_paper()
        slot = get_slot()
        self.assertTrue(slot.acquire(timeout=1))
        try:
            with patch("app.api.index_document.index_one_paper") as work:
                resp = self.client.post(f"/papers/{paper}/reindex")
        finally:
            slot.release()

        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], "indexing_busy")
        work.assert_not_called()
        self.assertEqual(self.usage(), 0)
        self.assertEqual(self.status(paper), "indexed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
