"""
Papers are shown by their real title, not their file name.

papers.title keeps the uploaded file name (it is an identity: Qdrant
labels, named-paper questions, duplicate answers). The title a person
recognises is read from the PDF into papers.display_title (migration
0008) and is only ever shown.

Covered here:
  - app/services/title_extractor.py, on PDFs generated in-process and on
    the repository's own fixtures: the largest type near the top of page
    1, rotated margin text skipped, words set without space characters,
    a cover sheet followed by the title on page 2, and metadata as the
    fallback when the page gives nothing usable;
  - /upload stores the title it finds, or '' when there is none;
  - GET /papers returns display_title alongside title;
  - POST /papers/find-titles fills in titles for papers uploaded before
    0008: only the caller's own papers, only those at rest, without
    moving updated_at (the lifecycle claim token), and without asking
    again once a paper has been looked at.

No network and no real Storage: fetch_pdf and upload_pdf are patched,
and the database is in-memory SQLite.
"""
import os
import sys
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

import pymupdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.auth import AuthenticatedIdentity, get_current_identity, get_current_owner_id  # noqa: E402
from app.db.models import Base, Paper  # noqa: E402
from app.services import title_extractor  # noqa: E402
from app.services.title_extractor import MAX_TITLE_CHARS, extract_display_title  # noqa: E402

OWNER = "a1a1a1a1-0000-4000-8000-a1a1a1a1a1a1"
OTHER_OWNER = "c3c3c3c3-0000-4000-8000-c3c3c3c3c3c3"
FIXTURES = os.path.join(BACKEND_DIR, "tests", "fixtures", "pdf")

BODY = [
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod.",
    "Tempor incididunt ut labore et dolore magna aliqua, ut enim ad minim.",
    "Veniam quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea.",
    "Commodo consequat, duis aute irure dolor in reprehenderit in voluptate.",
    "Velit esse cillum dolore eu fugiat nulla pariatur, excepteur sint occaecat.",
    "Cupidatat non proident, sunt in culpa qui officia deserunt mollit anim.",
]


def make_pdf(pages, metadata=None):
    """pages: a list of pages, each a list of (text, size, y[, rotate])."""
    document = pymupdf.open()
    for items in pages:
        page = document.new_page(width=595, height=842)
        for item in items:
            text, size, y = item[0], item[1], item[2]
            rotate = item[3] if len(item) > 3 else 0
            point = (40, y) if rotate else (72, y)
            page.insert_text(point, text, fontsize=size, rotate=rotate)
    if metadata:
        document.set_metadata(metadata)
    data = document.tobytes()
    document.close()
    return data


def body_lines(start_y=320, size=10):
    return [(line, size, start_y + i * 14) for i, line in enumerate(BODY)]


def paper_pdf(title_lines, title_size=20):
    items = [(line, title_size, 100 + i * (title_size + 6)) for i, line in enumerate(title_lines)]
    items.append(("Ada Lovelace and Alan Turing", 12, 200))
    return make_pdf([items + body_lines()])


class TestTitleFromFirstPage(unittest.TestCase):

    def test_the_largest_type_near_the_top_is_the_title(self):
        pdf = paper_pdf(["Graph Methods for Citation Aware Retrieval"])
        self.assertEqual(extract_display_title(pdf), "Graph Methods for Citation Aware Retrieval")

    def test_a_title_set_on_two_lines_is_joined(self):
        pdf = paper_pdf(["Graph Methods for Citation", "Aware Retrieval"])
        self.assertEqual(extract_display_title(pdf), "Graph Methods for Citation Aware Retrieval")

    def test_a_compound_split_across_lines_keeps_its_hyphen(self):
        pdf = paper_pdf(["Graph Methods for Citation-", "Aware Retrieval"])
        self.assertEqual(extract_display_title(pdf), "Graph Methods for Citation-Aware Retrieval")

    def test_rotated_margin_text_is_not_the_title(self):
        # arXiv prints its identifier sideways down the margin, in large type.
        items = [
            ("arXiv:2503.14162v2 [cs.AI] 16 May 2025", 28, 700, 90),
            ("Explainable Industrial Anomaly Detection", 18, 100),
            ("Ada Lovelace", 12, 200),
        ] + body_lines()
        self.assertEqual(
            extract_display_title(make_pdf([items])), "Explainable Industrial Anomaly Detection"
        )

    def test_words_placed_without_space_characters_get_their_spaces(self):
        # Each word is its own text object on one baseline, as in PDFs that
        # position words instead of writing space characters.
        document = pymupdf.open()
        page = document.new_page(width=595, height=842)
        x = 72
        for word in ["Explainable", "Industrial", "Anomaly", "Detection"]:
            page.insert_text((x, 100), word, fontsize=20)
            x += pymupdf.get_text_length(word, fontsize=20) + 6
        page.insert_text((72, 200), "Ada Lovelace", fontsize=12)
        for text, size, y in body_lines():
            page.insert_text((72, y), text, fontsize=size)
        pdf = document.tobytes()
        document.close()

        self.assertEqual(extract_display_title(pdf), "Explainable Industrial Anomaly Detection")

    def test_a_page_set_in_one_size_yields_no_title(self):
        self.assertIsNone(extract_display_title(make_pdf([body_lines(start_y=100)])))

    def test_a_large_line_low_on_the_page_is_not_the_title(self):
        items = body_lines(start_y=100) + [("A Figure Caption Set Large", 20, 700)]
        self.assertIsNone(extract_display_title(make_pdf([items])))

    def test_the_repository_fixtures(self):
        expected = {
            "two_column.pdf": "Pollinator Corridors and Rooftop Gardens",
            "single_column.pdf": "Seasonal Nectar Availability in Urban Apiaries",
        }
        for name, title in expected.items():
            with self.subTest(name=name):
                with open(os.path.join(FIXTURES, name), "rb") as handle:
                    self.assertEqual(extract_display_title(handle.read()), title)


class TestCoverSheetsAndMetadata(unittest.TestCase):

    def test_after_a_cover_sheet_the_title_on_page_2_is_used(self):
        # SSRN prepends a "Title Page" sheet set in one size.
        cover = [
            ("Title Page", 14, 60),
            ("Title:", 11, 90),
            ("Explainable Anomaly Segmentation", 12, 116),
            ("Author Information", 14, 170),
            ("Ada Lovelace, Analytical Engine Society", 12, 230),
        ] + body_lines(size=12)
        first_page = [
            ("Language Meets Vision for Explainable", 17, 120),
            ("Anomaly Segmentation", 17, 142),
            ("Abstract", 12, 260),
        ] + body_lines(size=12)
        pdf = make_pdf([cover, first_page])
        self.assertEqual(
            extract_display_title(pdf),
            "Language Meets Vision for Explainable Anomaly Segmentation",
        )

    def test_metadata_is_the_fallback_when_the_page_gives_nothing(self):
        pdf = make_pdf([body_lines(start_y=100)], metadata={"title": "A Real Title From Metadata"})
        self.assertEqual(extract_display_title(pdf), "A Real Title From Metadata")

    def test_the_page_wins_over_metadata(self):
        document_bytes = make_pdf(
            [[("The Title On The Page", 20, 100)] + body_lines()],
            metadata={"title": "Some Stale Template Title"},
        )
        self.assertEqual(extract_display_title(document_bytes), "The Title On The Page")

    def test_tool_defaults_in_metadata_are_ignored(self):
        for junk in ["Microsoft Word - draft3.docx", "paper.pdf", "Untitled", "C:\\work\\final.tex"]:
            with self.subTest(junk=junk):
                pdf = make_pdf([body_lines(start_y=100)], metadata={"title": junk})
                self.assertIsNone(extract_display_title(pdf))


class TestCleaning(unittest.TestCase):

    def test_trailing_footnote_marks_are_dropped(self):
        self.assertEqual(title_extractor._clean(["A Study of Bees∗"]), "A Study of Bees")
        self.assertEqual(title_extractor._clean(["A Study of Bees*†"]), "A Study of Bees")

    def test_ligatures_become_plain_letters(self):
        self.assertEqual(
            title_extractor._clean(["Interaction-\ufb01nder: a tool"]), "Interaction-finder: a tool"
        )

    def test_generic_lines_are_not_titles(self):
        for line in ["Abstract", "Research Article", "Title Page", "Preprint not peer reviewed"]:
            with self.subTest(line=line):
                self.assertIsNone(title_extractor._clean([line]))

    def test_too_short_or_too_long_is_refused(self):
        self.assertIsNone(title_extractor._clean(["Bees"]))
        self.assertIsNone(title_extractor._clean(["Bees " * 100]))
        self.assertIsNotNone(title_extractor._clean(["Bees and Wasps"]))

    def test_the_cap_matches_the_migration(self):
        with open(os.path.join(BACKEND_DIR, "migrations", "0008_paper_display_title.sql"), encoding="utf-8") as handle:
            self.assertIn(f"char_length(display_title) <= {MAX_TITLE_CHARS}", handle.read())

    def test_word_spaces_are_rebuilt_from_gaps(self):
        def ch(c, left, right):
            return {"c": c, "bbox": (left, 0, right, 20)}

        spans = [{"size": 20, "chars": [ch("A", 0, 10), ch("B", 11, 21), ch("C", 30, 40)]}]
        self.assertEqual(title_extractor._line_text(spans), "AB C")

    def test_anything_unreadable_is_none(self):
        self.assertIsNone(extract_display_title(b"%PDF-1.4 not really a pdf"))
        self.assertIsNone(extract_display_title(b""))


class RouteTestCase(unittest.TestCase):
    """The real app on in-memory SQLite; Storage patched."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
        patcher = patch("app.db.session.get_session_factory", return_value=self.SessionLocal)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.engine.dispose)

        from app.main import app

        self.app = app
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def sign_in_as(self, owner_id):
        self.app.dependency_overrides[get_current_owner_id] = lambda: owner_id
        self.app.dependency_overrides[get_current_identity] = lambda: AuthenticatedIdentity(
            owner_id=owner_id, token="user-jwt"
        )

    def seed(self, owner_id, title, status="indexed", display_title=None):
        paper_id = uuid.uuid4()
        session = self.SessionLocal()
        try:
            session.add(
                Paper(
                    id=paper_id,
                    owner_id=uuid.UUID(owner_id),
                    title=title,
                    display_title=display_title,
                    content_hash=uuid.uuid4().hex,
                    storage_path=f"{owner_id}/{paper_id}/original.pdf",
                    file_size_bytes=100,
                    status=status,
                    created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                    updated_at=datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=timezone.utc),
                )
            )
            session.commit()
        finally:
            session.close()
        return paper_id

    def row(self, paper_id):
        session = self.SessionLocal()
        try:
            return session.get(Paper, paper_id)
        finally:
            session.close()


class TestUploadStoresTheTitle(RouteTestCase):

    def upload(self, data):
        return self.client.post("/upload", files={"file": ("2503.14162v2.pdf", data, "application/pdf")})

    def stored(self):
        session = self.SessionLocal()
        try:
            return session.query(Paper).filter(Paper.owner_id == uuid.UUID(OWNER)).one()
        finally:
            session.close()

    def test_a_new_upload_keeps_the_file_name_and_stores_the_title(self):
        self.sign_in_as(OWNER)
        pdf = paper_pdf(["EIAD: Explainable Industrial Anomaly Detection"])
        with patch("app.api.upload.upload_pdf", return_value="ignored"):
            resp = self.upload(pdf)

        self.assertEqual(resp.status_code, 200, resp.text)
        paper = self.stored()
        self.assertEqual(paper.title, "2503.14162v2.pdf")
        self.assertEqual(paper.display_title, "EIAD: Explainable Industrial Anomaly Detection")

    def test_no_title_found_is_recorded_as_empty(self):
        self.sign_in_as(OWNER)
        with patch("app.api.upload.upload_pdf", return_value="ignored"):
            resp = self.upload(b"%PDF-1.4 no readable page")

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self.stored().display_title, "")


class TestPapersListShowsTheTitle(RouteTestCase):

    def test_display_title_is_returned_beside_the_file_name(self):
        self.seed(OWNER, "a.pdf", display_title="A Real Title")
        self.seed(OWNER, "b.pdf", display_title="")
        self.seed(OWNER, "c.pdf", display_title=None)
        self.sign_in_as(OWNER)

        resp = self.client.get("/papers")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["papers"], ["a.pdf", "b.pdf", "c.pdf"])  # unchanged contract
        by_title = {p["title"]: p["display_title"] for p in body["papers_detailed"]}
        self.assertEqual(by_title, {"a.pdf": "A Real Title", "b.pdf": "", "c.pdf": None})


class TestFindTitles(RouteTestCase):

    def test_requires_sign_in(self):
        self.assertEqual(self.client.post("/papers/find-titles").status_code, 401)

    def test_fills_in_only_the_callers_papers_at_rest(self):
        mine = self.seed(OWNER, "2503.14162v2.pdf")
        uploaded = self.seed(OWNER, "draft.pdf", status="uploaded")
        already = self.seed(OWNER, "done.pdf", display_title="Already Titled Paper")
        busy = self.seed(OWNER, "busy.pdf", status="indexing")
        leaving = self.seed(OWNER, "leaving.pdf", status="deleting")
        theirs = self.seed(OTHER_OWNER, "theirs.pdf")
        self.sign_in_as(OWNER)

        pdf = paper_pdf(["EIAD: Explainable Industrial Anomaly Detection"])
        with patch("app.api.papers.fetch_pdf", return_value=pdf) as fetch:
            resp = self.client.post("/papers/find-titles")

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"status": "success", "checked": 2, "found": 2, "remaining": 0})

        fetched = {call.kwargs["paper_id"] for call in fetch.call_args_list}
        self.assertEqual(fetched, {str(mine), str(uploaded)})
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs["owner_id"], OWNER)

        self.assertEqual(self.row(mine).display_title, "EIAD: Explainable Industrial Anomaly Detection")
        self.assertEqual(self.row(mine).title, "2503.14162v2.pdf")
        self.assertEqual(self.row(already).display_title, "Already Titled Paper")
        self.assertIsNone(self.row(busy).display_title)
        self.assertIsNone(self.row(leaving).display_title)
        self.assertIsNone(self.row(theirs).display_title)

    def test_updated_at_does_not_move(self):
        # updated_at is the lifecycle claim token and the re-indexed-since
        # watermark; a display title must change neither.
        mine = self.seed(OWNER, "paper.pdf")
        before = self.row(mine).updated_at
        self.sign_in_as(OWNER)

        with patch("app.api.papers.fetch_pdf", return_value=paper_pdf(["A Real Paper Title"])):
            self.client.post("/papers/find-titles")

        self.assertEqual(self.row(mine).updated_at, before)

    def test_a_paper_without_a_title_is_not_read_again(self):
        mine = self.seed(OWNER, "scan.pdf")
        self.sign_in_as(OWNER)

        with patch("app.api.papers.fetch_pdf", return_value=b"%PDF-1.4 unreadable") as fetch:
            first = self.client.post("/papers/find-titles").json()
            second = self.client.post("/papers/find-titles").json()

        self.assertEqual(first, {"status": "success", "checked": 1, "found": 0, "remaining": 0})
        self.assertEqual(second, {"status": "success", "checked": 0, "found": 0, "remaining": 0})
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.row(mine).display_title, "")

    def test_a_storage_failure_leaves_the_paper_for_later(self):
        mine = self.seed(OWNER, "paper.pdf")
        self.sign_in_as(OWNER)

        with patch("app.api.papers.fetch_pdf", side_effect=RuntimeError("storage down")):
            resp = self.client.post("/papers/find-titles")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "success", "checked": 1, "found": 0, "remaining": 1})
        self.assertIsNone(self.row(mine).display_title)

    def test_works_in_batches(self):
        for n in range(12):
            self.seed(OWNER, f"paper{n:02d}.pdf")
        self.sign_in_as(OWNER)

        with patch("app.api.papers.fetch_pdf", return_value=paper_pdf(["A Real Paper Title"])):
            first = self.client.post("/papers/find-titles").json()
            second = self.client.post("/papers/find-titles").json()

        self.assertEqual((first["checked"], first["remaining"]), (10, 2))
        self.assertEqual((second["checked"], second["remaining"]), (2, 0))


if __name__ == "__main__":
    unittest.main()
