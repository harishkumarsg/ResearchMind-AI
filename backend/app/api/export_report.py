from fastapi import APIRouter, Depends, Response, status

from sqlalchemy.orm import Session

from app.core.auth import get_current_owner_id
from app.core.usage_guard import guard_cheap_read
from app.db.models import Report
from app.db.session import get_db_session

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    PageBreak
)

from reportlab.lib.styles import (
    getSampleStyleSheet,
    ParagraphStyle
)

from reportlab.lib.enums import TA_CENTER

from reportlab.lib.pagesizes import letter

from datetime import datetime

import io
import re
import uuid

router = APIRouter()

#: Dash-like characters with no glyph in WinAnsiEncoding, which is the
#: encoding reportlab uses for the base-14 Helvetica this export renders
#: with. With no glyph reportlab emits .notdef, which prints as a solid
#: black square: a shipped PDF showed "multi<square>modal" wherever the
#: model had written a U+2011 NON-BREAKING HYPHEN.
#:
#: U+2013 EN DASH, U+2014 EM DASH and U+2022 BULLET are deliberately NOT
#: listed. WinAnsi does have those three (0x96, 0x97, 0x95), they render
#: correctly today, and rewriting them would change output that is
#: already right.
_UNSUPPORTED_DASHES = {
    0x2010: "-",  # HYPHEN
    0x2011: "-",  # NON-BREAKING HYPHEN
    0x2012: "-",  # FIGURE DASH
    0x2015: "-",  # HORIZONTAL BAR
    0x2212: "-",  # MINUS SIGN
}


def normalize_dashes(text: str) -> str:
    """Replace dashes reportlab cannot render with ASCII "-".

    Export-path only, on a local string. The stored report is never
    rewritten, so the database keeps exactly what the model produced and
    every other consumer of that row is unaffected.
    """
    if not text:
        return text

    return text.translate(_UNSUPPORTED_DASHES)


#: A line that is only a References heading: "## References",
#: "**References**", "References:", "5. References", "### V. References".
_REFERENCES_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:(?:\d+|[IVXivx]+)\.?\s+)?"
    r"references\s*:?\s*(?:\*\*|__)?\s*:?\s*$",
    re.IGNORECASE,
)

_MARKDOWN_HEADING = re.compile(r"^\s*#{1,6}\s+\S")


def strip_trailing_references(report: str) -> str:
    """Remove a References section the model wrote at the end of a report.

    Only a section that starts with a heading line and runs to the end of
    the report is removed: the last References heading, provided no other
    markdown heading follows it. The word "references" anywhere else,
    such as in a sentence ("the references to prior work..."), leaves the
    report untouched. The old rule cut everything after the first
    occurrence of the word, wherever it was.

    Export-path only, like normalize_dashes: the stored row is unchanged.
    """
    if not report:
        return report

    lines = report.split("\n")
    heading = next(
        (i for i in range(len(lines) - 1, -1, -1) if _REFERENCES_HEADING.match(lines[i])),
        None,
    )
    if heading is None:
        return report
    if any(_MARKDOWN_HEADING.match(line) for line in lines[heading + 1:]):
        return report

    return "\n".join(lines[:heading]).rstrip()


@router.get("/export-report")
def export_report(
    response: Response,
    owner_id: str = Depends(get_current_owner_id),
    _cheap_read: str = Depends(guard_cheap_read),
    db: Session = Depends(get_db_session)
):

    try:

        # ==================================
        # Load Report — the owner's most recent row in Postgres
        #
        # The filter uses owner_id from get_current_owner_id, i.e. the
        # verified JWT `sub`. No client-supplied value reaches this query,
        # and the route exposes no report identifier at all, so a caller
        # cannot name — let alone read — another user's report. A report
        # belonging to someone else simply is not in this result set.
        #
        # This replaces the previous in-process memory read plus
        # latest_report_<owner>.txt / latest_sources_<owner>.txt fallback.
        # Both were lost on restart and on Render's ephemeral disk; the
        # row is the durable record written by /research.
        # ==================================

        report_row = (
            db.query(Report)
            .filter(Report.owner_id == uuid.UUID(owner_id))
            .order_by(Report.created_at.desc())
            .first()
        )

        report = report_row.report_markdown if report_row else ""

        citations = (report_row.citations or []) if report_row else []

        query = report_row.query if report_row else ""

        # ==================================
        # Validation
        # ==================================

        if not report:

            # 404, not a 200 error body. The old shape left response.ok
            # true, so the browser saved a JSON payload under the name
            # research-report.pdf. A caller whose report belongs to
            # someone else lands here too: the owner filter above simply
            # returns nothing, so this reveals no other owner's state.
            response.status_code = status.HTTP_404_NOT_FOUND

            return {

                "status": "error",

                "message":
                "No research report found. Generate a report first."
            }

        # ==================================
        # Remove AI References — only a trailing section under a
        # References heading. The PDF builds its own References page
        # from the persisted citations below.
        # ==================================

        report = strip_trailing_references(report)

        # ==================================
        # Render-safe dashes — see normalize_dashes(). Applied here so
        # every Paragraph built below inherits it, and to the query,
        # which reaches the cover page by a separate path.
        # ==================================

        report = normalize_dashes(report)

        query = normalize_dashes(query)

        # ==================================
        # PDF Setup
        # ==================================

        # Built entirely in memory. Previously this wrote
        # ResearchMind_Report_<owner>.pdf next to the process and served
        # it from there, which left one file per user accumulating on
        # disk — a disk that is ephemeral on Render anyway, so the file
        # was never a durable artifact, only litter. reportlab accepts
        # any binary file-like object, so a BytesIO needs no other change.
        buffer = io.BytesIO()

        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            leftMargin=40,
            rightMargin=40,
            topMargin=40,
            bottomMargin=40
        )

        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            "TitleStyle",
            parent=styles["Title"],
            alignment=TA_CENTER
        )

        subtitle_style = ParagraphStyle(
            "SubtitleStyle",
            parent=styles["BodyText"],
            alignment=TA_CENTER
        )

        content = []

        # ==================================
        # Cover Section
        # ==================================

        content.append(
            Paragraph(
                "ResearchMind AI Research Report",
                title_style
            )
        )

        content.append(
            Spacer(1, 20)
        )

        if query:

            content.append(
                Paragraph(
                    f"<b>Research Topic:</b> {query}",
                    subtitle_style
                )
            )

            content.append(
                Spacer(1, 8)
            )

        content.append(
            Paragraph(
                f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                subtitle_style
            )
        )

        content.append(
            Spacer(1, 25)
        )

        # ==================================
        # Report Body
        # ==================================

        for line in report.split("\n"):

            line = line.strip()

            if not line:
                continue

            line = line.replace(
                "&",
                "&amp;"
            )

            formatted_line = re.sub(
                r"\*\*(.*?)\*\*",
                r"<b>\1</b>",
                line
            )

            # ------------------------------
            # Heading
            # ------------------------------

            if line.startswith("###"):

                heading = (
                    line
                    .replace(
                        "###",
                        ""
                    )
                    .strip()
                )

                content.append(
                    Paragraph(
                        heading,
                        styles["Heading2"]
                    )
                )

                content.append(
                    Spacer(1, 8)
                )

                continue

            # ------------------------------
            # Bullet
            # ------------------------------

            if (
                line.startswith("-")
                or
                line.startswith("*")
            ):

                cleaned = (
                    line
                    .lstrip("-*")
                    .strip()
                )

                cleaned = re.sub(
                    r"\*\*(.*?)\*\*",
                    r"<b>\1</b>",
                    cleaned
                )

                content.append(
                    Paragraph(
                        f"• {cleaned}",
                        styles["BodyText"]
                    )
                )

                content.append(
                    Spacer(1, 4)
                )

                continue

            # ------------------------------
            # Paragraph
            # ------------------------------

            content.append(
                Paragraph(
                    formatted_line,
                    styles["BodyText"]
                )
            )

            content.append(
                Spacer(1, 6)
            )

        # ==================================
        # References
        # ==================================

        if citations:

            content.append(
                PageBreak()
            )

            content.append(
                Paragraph(
                    "References",
                    styles["Heading1"]
                )
            )

            content.append(
                Spacer(1, 12)
            )

            grouped_refs = {}

            for item in citations:

                paper = (
                    item.get(
                        "paper",
                        "Unknown Paper"
                    )
                    .replace("_", " ")
                    .strip()
                )

                source = item.get(
                    "source",
                    ""
                )

                page = str(
                    item.get(
                        "page",
                        ""
                    )
                )

                if paper not in grouped_refs:

                    grouped_refs[paper] = {

                        "source": source,

                        "pages": set()
                    }

                if page:
                    grouped_refs[
                        paper
                    ]["pages"].add(
                        page
                    )

            sorted_papers = sorted(
                grouped_refs.keys()
            )

            for index, paper in enumerate(
                sorted_papers,
                start=1
            ):

                data = grouped_refs[
                    paper
                ]

                pages = sorted(
                    list(
                        data["pages"]
                    ),
                    key=lambda x:
                    int(x)
                    if x.isdigit()
                    else 9999
                )

                page_text = ", ".join(
                    pages
                )

                ref_text = (
                    f"<b>[{index}]</b> "
                    f"{paper}<br/>"
                    f"Source: {data['source']}<br/>"
                    f"Pages Referenced: {page_text}"
                )

                ref_text = normalize_dashes(ref_text)

                content.append(
                    Paragraph(
                        ref_text,
                        styles["BodyText"]
                    )
                )

                content.append(
                    Spacer(1, 10)
                )

        # ==================================
        # Build PDF
        # ==================================

        doc.build(content)

        # ==================================
        # Return PDF — bytes straight from the buffer, nothing on disk
        # ==================================

        return Response(
            content=buffer.getvalue(),
            media_type="application/pdf",
            headers={
                "Content-Disposition":
                'attachment; filename="ResearchMind_Report.pdf"'
            }
        )

    except Exception as e:

        return {

            "status": "error",

            "message": str(e)
        }