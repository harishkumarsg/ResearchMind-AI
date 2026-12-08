import logging
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.core.auth import get_current_owner_id
from app.core.usage_guard import guard_cheap_read
from app.db.models import Paper
from app.db.session import get_db_session
from app.services.storage import fetch_pdf, log_storage_failure
from app.services.title_extractor import extract_display_title

router = APIRouter()

#: Storage failures are logged through storage.log_storage_failure only:
#: exception type and status codes, never the message, URL or key.
logger = logging.getLogger(__name__)

#: Papers read per /papers/find-titles request. The client asks again
#: while `remaining` is above zero and the last request made progress.
FIND_TITLES_BATCH = 10

#: Resting states only. A paper being uploaded, indexed or deleted is
#: held by a lifecycle claim (app/services/paper_lifecycle.py) and is
#: left alone; it is picked up on a later request once it has settled.
_TITLE_READY_STATUSES = ("uploaded", "indexed")


@router.get("/papers")
def list_papers(
    owner_id: str = Depends(get_current_owner_id),
    db: Session = Depends(get_db_session),
):
    owner_uuid = uuid.UUID(owner_id)  # SQLAlchemy's Uuid columns require an actual UUID object

    # Every paper this owner has, in any state. The owner_id filter is
    # the verified JWT `sub`; another owner's row cannot appear here, and
    # neither can their status_detail.
    owned = (
        db.query(Paper)
        .filter(Paper.owner_id == owner_uuid)
        .order_by(Paper.title)
        .all()
    )

    indexed = [p for p in owned if p.status == "indexed"]

    return {
        "status": "success",

        # Unchanged contract: the titles that are ready to query. Every
        # existing consumer reads this and must keep working.
        "papers": [p.title for p in indexed],

        # Additive. Lets the UI show uploading/indexing/failed papers,
        # which were previously invisible because they are not "indexed".
        # status_detail is written by upload.py and index_document.py and
        # is always application-authored — never a raw exception.
        "papers_detailed": [
            {
                "paper_id": str(p.id),
                "title": p.title,
                # Additive (migration 0008). None: not looked for yet;
                # "": looked for, none found. Show `title` in both cases.
                "display_title": p.display_title,
                "status": p.status,
                "status_detail": p.status_detail,
            }
            for p in owned
        ],
    }


@router.post("/papers/find-titles")
def find_titles(
    owner_id: str = Depends(guard_cheap_read),
    db: Session = Depends(get_db_session),
):
    """Looks for the real title of the caller's papers that have none yet.

    For papers uploaded before migration 0008, which only know their file
    name. Each PDF is fetched once and only its first page (or two, after
    a cover sheet) is read: nothing is re-embedded and no provider is
    called, so this is not a re-index.

    SECURITY: fetch_pdf() uses the service-role client, which bypasses
    RLS. It is only ever given ids from rows that this query found under
    `owner_id`, the verified JWT `sub`, so it can only read the caller's
    own PDFs. No paper id comes from the client.

    The write is conditional and leaves updated_at alone. updated_at is
    the lifecycle claim token and the "re-indexed since" watermark
    (paper_lifecycle.py); a display title is neither, so setting one must
    not invalidate an index run's claim or mark analyses stale.
    """
    owner_uuid = uuid.UUID(owner_id)
    pending = (
        db.query(Paper)
        .filter(
            Paper.owner_id == owner_uuid,
            Paper.display_title.is_(None),
            Paper.status.in_(_TITLE_READY_STATUSES),
        )
        .order_by(Paper.created_at)
        .limit(FIND_TITLES_BATCH)
        .all()
    )

    found = 0
    for paper in pending:
        try:
            pdf_bytes = fetch_pdf(owner_id=owner_id, paper_id=str(paper.id))
        except Exception as e:
            # Left NULL, so a later request tries this paper again.
            log_storage_failure(logger, "find-titles fetch", e)
            continue

        title = extract_display_title(pdf_bytes) or ""
        written = db.execute(
            update(Paper)
            .where(
                Paper.id == paper.id,
                Paper.owner_id == owner_uuid,
                Paper.display_title.is_(None),
                Paper.status.in_(_TITLE_READY_STATUSES),
            )
            .values(display_title=title, updated_at=Paper.updated_at)
        ).rowcount
        db.commit()
        if written and title:
            found += 1

    remaining = (
        db.query(func.count(Paper.id))
        .filter(
            Paper.owner_id == owner_uuid,
            Paper.display_title.is_(None),
            Paper.status.in_(_TITLE_READY_STATUSES),
        )
        .scalar()
    )

    return {
        "status": "success",
        "checked": len(pending),
        "found": found,
        "remaining": remaining,
    }
