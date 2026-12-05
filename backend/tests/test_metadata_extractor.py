"""
Paper-level authors and keywords (app/services/metadata_extractor.py).

extract_authors used to return the first capitalised line of the paper, which
is its title ("EIAD: Explainable Industrial Anomaly Detection"), a journal
header ("Vol. 16, No. 3, 2026, ...") or "Title Page". extract_keywords read
only to the end of the heading's line, so a wrapped list was cut where the
PDF broke it ("..., Large Vision-"). extract_abstract read from the first
"abstract" anywhere in the text to a Keywords heading, so it returned nothing
for a paper without one, started inside an SSRN footer URL
(".../abstract=5745634") and kept the dash of "Abstract—".

The front matter below copies the layouts of the five retrieval-eval papers
with invented names and titles:

  * one comma-separated author line with numeric and dagger markers;
  * one author per line under a two-line title;
  * two authors on one line separated only by markers;
  * a journal header, a running head, a title wrapped at a hyphen, and
    authors separated by affiliation and email lines;
  * an SSRN-style title page with an "Author names:" label.

Offline: synthetic text only, no PDF, provider or database.
"""
import os
import sys
import unittest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap; must precede every app import

from app.services.metadata_extractor import (  # noqa: E402
    ABSTRACT_MAX_CHARS,
    AUTHORS_MAX_CHARS,
    KEYWORDS_MAX_CHARS,
    UNKNOWN_AUTHORS,
    extract_abstract,
    extract_authors,
    extract_keywords,
)

BODY = "\n".join(["Body text of the paper continues here."] * 5)

COMMA_LINE = """ACME: Explainable Widget Fault Detection
Via Multi-Modal Large Language Models
Alice Moreno1, Bao Tran1, Chiara Rossi2, Dev Patel1, Elena Petrova1,†
1Northfield University
{alice, bao, dev, elena}@northfield.edu
Abstract—We study widget faults.
Index Terms—Widget fault detection, Large Vision-
Language Model, Zero-shot Setting, WFQA Dataset
I. INTRODUCTION
""" + BODY

ONE_PER_LINE = """Towards Explainable Widget Fault Detection
via Knowledge-Guided Latent Reasoning
Farah Haddad1
Gustavo Lima1∗
Hana Sato2
Ivan Horvat3
Abstract
We propose a method.
""" + BODY

SHARED_LINE = """Reasoning-Driven Fault Detection and Localization
with Image-Level Supervision
Jonas Berg1,2
Kwame Mensah1
Lena Fischer1,2* Marco Bianchi1,2*
1State Key Laboratory of Widgets, Southgate University, Southgate
{jonas, kwame}@southgate.edu
Abstract
Multimodal models.
""" + BODY

JOURNAL_LAYOUT = """Widget Science & Applied Research Letters
Vol. 16, No. 3, 2026, 36545-36551
36545

www.example.org
Nadia et al.: Autonomous Widget Classification in Factories: A Novel Few-Shot Vision-Language …

Autonomous Widget Classification in
Factories: A Novel Few-Shot Vision-
Language Modeling Approach

Oscar Nadia Lindqvist
Faculty of Control and Automation, Eastport Power University, Eastport, Freedonia
oscar@example.com

Priya Raman
Faculty of Control and Automation, Eastport Power University, Eastport, Freedonia
priya@example.edu (corresponding author)
Received: 21 March 2026 | Revised: 4 May 2026 | Accepted: 11 May 2026
ABSTRACT
Inspection systems are opaque.
Keywords-Automated Optical Inspection (AOI); Vision–Language Model (VLM); zero-shot defect
classification; smart manufacturing; anomaly detection
I.
INTRODUCTION
In the era of Industry 4.0, inspection matters, and so do widgets.
""" + BODY

TITLE_PAGE = """Title Page
Title:
(Language Meets Widgets: A Guided Multimodal Framework for
Explainable Widget Segmentation)
Author Information
Author names:
Quinn Abdul Rahman a,*, Rosa Jiang a, Samuel Okafor b, Tara Ma a, Uma Abdul Rahman c.
Affiliations:
(a School of Computing, Westlake University,
Westlake, 450001, Freedonia
First author:
Quinn Abdul Rahman
Abstract
Widgets fail.
Keywords: Visual Language Models, Anomaly segmentation, Computer Vision,
Industrial Data
Preprint submitted to Journal of Widget Integration
October 29, 2025

1. Introduction
""" + BODY


class TestExtractAuthors(unittest.TestCase):

    def test_comma_separated_line_skips_the_title_and_strips_markers(self):
        self.assertEqual(
            extract_authors(COMMA_LINE),
            "Alice Moreno, Bao Tran, Chiara Rossi, Dev Patel, Elena Petrova",
        )

    def test_one_author_per_line_keeps_every_name(self):
        self.assertEqual(
            extract_authors(ONE_PER_LINE),
            "Farah Haddad, Gustavo Lima, Hana Sato, Ivan Horvat",
        )

    def test_two_names_separated_only_by_markers(self):
        self.assertEqual(
            extract_authors(SHARED_LINE),
            "Jonas Berg, Kwame Mensah, Lena Fischer, Marco Bianchi",
        )

    def test_journal_header_running_head_and_wrapped_title_are_skipped(self):
        # "Language Modeling Approach" continues "...Vision-" and is title.
        self.assertEqual(extract_authors(JOURNAL_LAYOUT), "Oscar Nadia Lindqvist, Priya Raman")

    def test_author_label_wins_and_letter_markers_are_removed(self):
        self.assertEqual(
            extract_authors(TITLE_PAGE),
            "Quinn Abdul Rahman, Rosa Jiang, Samuel Okafor, Tara Ma, Uma Abdul Rahman",
        )

    def test_label_with_names_on_the_same_line(self):
        text = "A Study of Widgets\nAuthors: Vera Novak and Wen Li\nAbstract\nText."
        self.assertEqual(extract_authors(text), "Vera Novak, Wen Li")

    def test_title_is_never_returned(self):
        for text in (COMMA_LINE, ONE_PER_LINE, SHARED_LINE, JOURNAL_LAYOUT, TITLE_PAGE):
            first_line = text.split("\n", 1)[0]
            self.assertNotIn(first_line, extract_authors(text))

    def test_names_after_the_abstract_are_not_authors(self):
        text = "A Title Line\nAbstract\nXavier Young\nYara Zane\n" + BODY
        self.assertEqual(extract_authors(text), UNKNOWN_AUTHORS)

    def test_no_names_gives_the_sentinel(self):
        self.assertEqual(extract_authors(""), UNKNOWN_AUTHORS)
        self.assertEqual(extract_authors("Just A Title\nabstract here"), UNKNOWN_AUTHORS)

    def test_particles_and_initials_are_names(self):
        text = "Some Title\nMaria de la Cruz, J. R. Tolkien, Ludwig van Beethoven\nAbstract\n"
        self.assertEqual(
            extract_authors(text), "Maria de la Cruz, J. R. Tolkien, Ludwig van Beethoven"
        )

    def test_duplicates_are_listed_once(self):
        text = "Some Title\nAda Lovelace\nAda Lovelace\nAbstract\n"
        self.assertEqual(extract_authors(text), "Ada Lovelace")

    def test_long_author_lists_are_cut_after_a_whole_name(self):
        names = [f"Author{chr(65 + i % 26)}x Surname{chr(65 + i // 26)}y" for i in range(60)]
        text = "Some Title\n" + "\n".join(names) + "\nAbstract\n"
        out = extract_authors(text)
        self.assertLessEqual(len(out), AUTHORS_MAX_CHARS)
        self.assertTrue(all(part in names for part in out.split(", ")))


class TestExtractKeywords(unittest.TestCase):

    def test_wrapped_list_at_a_hyphen_is_joined(self):
        self.assertEqual(
            extract_keywords(COMMA_LINE),
            "Widget fault detection, Large Vision-Language Model, Zero-shot Setting, WFQA Dataset",
        )

    def test_wrapped_list_mid_term_is_joined_and_stops_at_the_heading(self):
        self.assertEqual(
            extract_keywords(JOURNAL_LAYOUT),
            "Automated Optical Inspection (AOI); Vision–Language Model (VLM); "
            "zero-shot defect classification; smart manufacturing; anomaly detection",
        )

    def test_list_stops_before_unrelated_text(self):
        self.assertEqual(
            extract_keywords(TITLE_PAGE),
            "Visual Language Models, Anomaly segmentation, Computer Vision, Industrial Data",
        )

    def test_no_heading_gives_empty(self):
        self.assertEqual(extract_keywords(ONE_PER_LINE), "")

    def test_the_word_keywords_inside_a_sentence_is_not_a_heading(self):
        text = "We match keywords against titles.\nKey words: alpha, beta\n\nBody."
        self.assertEqual(extract_keywords(text), "alpha, beta")

    def test_heading_on_its_own_line(self):
        self.assertEqual(extract_keywords("Keywords\n\nalpha; beta; gamma\n\n1 Introduction"),
                         "alpha; beta; gamma")

    def test_line_break_inside_a_word_is_rejoined(self):
        self.assertEqual(extract_keywords("Keywords: anomaly detec-\ntion, widgets\n\nBody"),
                         "anomaly detection, widgets")

    def test_trailing_period_is_dropped(self):
        self.assertEqual(extract_keywords("Keywords: alpha, beta.\nNext paragraph"),
                         "alpha, beta")

    def test_long_list_is_cut_at_a_term_boundary(self):
        terms = [f"term{i:03d} widget" for i in range(80)]
        out = extract_keywords("Keywords: " + ", ".join(terms) + "\n\nBody")
        self.assertLessEqual(len(out), KEYWORDS_MAX_CHARS)
        self.assertTrue(all(part in terms for part in out.split(", ")), out[-40:])

    def test_long_unseparated_list_is_cut_at_a_word_boundary(self):
        words = " ".join(f"word{i:03d}" for i in range(120))
        out = extract_keywords("Keywords: " + words + "\n\nBody")
        self.assertLessEqual(len(out), KEYWORDS_MAX_CHARS)
        self.assertIn(out.split(" ")[-1], words.split(" "))


IEEE_ABSTRACT = """ACME: Widget Fault Detection
Alice Moreno1, Bao Tran1
1Northfield University
Abstract—Widget fault detection is critical to
ensure product quality. Although exist-
ing methods work, large multi-
modal models remain state-of-the-
art and Vision-
Language models help.
Index Terms—Widget fault detection, Zero-shot Setting
I. INTRODUCTION
""" + BODY

NEURIPS_ABSTRACT = """Towards Explainable Widget Fault Detection
Farah Haddad1
Gustavo Lima1
Abstract
Widget fault detection demands precise reasoning over fine-grained de-
fect patterns. The code will be publicly available at
https://github.com/example/widgets.
1
Introduction
Widget faults are common.
""" + BODY + """
Paper Checklist
Question: Do the main claims made in the abstract and introduction accurately reflect the
paper's contributions and scope?
"""

CVPR_ABSTRACT = """Reasoning-Driven Fault Detection
Jonas Berg1
{jonas}@southgate.edu
Abstract
Multimodal models have recently
demonstrated remarkable abili-
ties for widget detection.
Code is available at
https://github.com/example/widgets.
1. Introduction
Widget detection matters.
""" + BODY

SSRN_ABSTRACT = """Title Page
Author names:
Quinn Abdul Rahman a,*
This preprint research paper has not been peer reviewed. Electronic copy available at: https://ssrn.com/abstract=1234567
Preprint not peer reviewed

Language Meets Widgets: A Guided Multimodal Framework
Abstract
Widget detection is critical for reliabil-
ity across factories.
Keywords: Visual Language Models, Anomaly segmentation,
Industrial Data
Preprint submitted to Journal of Widget Integration
This preprint research paper has not been peer reviewed. Electronic copy available at: https://ssrn.com/abstract=1234567
Preprint not peer reviewed

1. Introduction
""" + BODY


class TestExtractAbstract(unittest.TestCase):

    def test_ieee_dash_heading_with_index_terms(self):
        # No leading dash; "exist-ing" and "multi-modal" are rejoined,
        # "state-of-the-art" and "Vision-Language" keep their hyphens.
        self.assertEqual(
            extract_abstract(IEEE_ABSTRACT),
            "Widget fault detection is critical to ensure product quality. "
            "Although existing methods work, large multimodal models remain "
            "state-of-the-art and Vision-Language models help.",
        )

    def test_no_keywords_ends_at_a_numbered_introduction_on_two_lines(self):
        # The "1" line before "Introduction" is not part of the abstract, and
        # the checklist's "the abstract and introduction" is never the heading.
        self.assertEqual(
            extract_abstract(NEURIPS_ABSTRACT),
            "Widget fault detection demands precise reasoning over fine-grained "
            "defect patterns. The code will be publicly available at "
            "https://github.com/example/widgets.",
        )

    def test_no_keywords_ends_at_a_numbered_introduction(self):
        self.assertEqual(
            extract_abstract(CVPR_ABSTRACT),
            "Multimodal models have recently demonstrated remarkable abilities "
            "for widget detection. Code is available at "
            "https://github.com/example/widgets.",
        )

    def test_uppercase_heading_ends_at_keywords_dash(self):
        self.assertEqual(extract_abstract(JOURNAL_LAYOUT), "Inspection systems are opaque.")

    def test_ssrn_footer_url_is_not_the_heading(self):
        self.assertEqual(
            extract_abstract(SSRN_ABSTRACT),
            "Widget detection is critical for reliability across factories.",
        )

    def test_heading_variants(self):
        for text in (
            "Abstract. We study widgets.\n1 Introduction\n",
            "Abstract: We study widgets.\nKeywords: a, b\n",
            "ABSTRACT \nWe study widgets.\nI. INTRODUCTION\n",
            "a b s t r a c t\nWe study widgets.\n1. Introduction\n",
            "Abstract We study widgets.\n\nRunning head\n",
            "Abstract\n\nWe study widgets.\n1 Background\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_abstract(text + BODY), "We study widgets.")

    def test_a_page_break_ends_an_abstract_without_markers(self):
        text = "Abstract\nWidgets fail.\n\nJournal of Widgets 2026\nmore text\n" + BODY
        self.assertEqual(extract_abstract(text), "Widgets fail.")

    def test_abstract_inside_a_sentence_or_url_is_not_a_heading(self):
        for text in (
            "We read the\nabstract and introduction of each paper.\n",
            "Available at: https://ssrn.com/abstract=1234567\n",
            "This work studies abstract widgets.\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_abstract(text + BODY), "")

    def test_no_heading_returns_empty(self):
        self.assertEqual(extract_abstract(BODY), "")

    def test_a_late_heading_is_not_taken(self):
        text = BODY + "\n" + "x" * 20000 + "\nAbstract\nAn appendix.\n"
        self.assertEqual(extract_abstract(text), "")

    def test_long_abstract_is_cut_after_a_whole_sentence(self):
        text = "Abstract\n" + "This sentence is about widgets. " * 200
        out = extract_abstract(text)
        self.assertLessEqual(len(out), ABSTRACT_MAX_CHARS)
        self.assertGreater(len(out), ABSTRACT_MAX_CHARS // 2)
        self.assertTrue(out.endswith("widgets."), out[-40:])

    def test_compound_keyword_broken_at_a_hyphen_keeps_it(self):
        self.assertEqual(
            extract_keywords("Keywords: state-of-the-\nart methods, widgets\n\n" + BODY),
            "state-of-the-art methods, widgets",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
