import os
import tempfile
import uuid

from fastapi import APIRouter, Depends, HTTPException
from qdrant_client.models import FieldCondition, Filter, MatchValue, PointIdsList, PointStruct
from sqlalchemy.orm import Session

from typing import Callable, NoReturn, Optional

from app.api.paper_file import resolve_owned_paper
from app.core import limits as limits_config
from app.core.limits import QuotaExceeded
from app.core.providers import classify_provider_error
from app.core.indexing_slot import indexing_slot
from app.core.quota import charge as charge_quota
from app.core.usage_guard import precheck_index_run
from app.db.models import Paper
from app.db.session import get_db_session
from app.rag.chunker import create_chunks
from app.rag.embedder import create_embeddings
from app.rag.vector_store import COLLECTION_NAME, client, create_collection
from app.services import paper_lifecycle
from app.services.metadata_extractor import (
    extract_abstract,
    extract_authors,
    extract_keywords,
)
from app.services.pdf_loader import extract_pdf_pages
from app.services.reference_filter import drop_reference_text
from app.services.storage import fetch_pdf
from app.services.text_cleaner import clean_text

router = APIRouter()

#: Authored here, never interpolated from an exception. status_detail is
#: shown in the UI; a provider failure already has a neutral classified
#: message, and anything unclassified must not arrive as str(e).
INDEXING_FAILED_DETAIL = "Processing this paper failed. Please try again."

#: POST /papers/{paper_id}/reindex. Statuses a re-index may start from:
#: an indexed paper, and a failed one, so that a re-index which failed
#: after touching the vectors can be retried from the same button.
REINDEXABLE_STATUSES = ("indexed", "failed")

#: Every re-index response below is authored here, like delete_paper's.
REINDEX_BUSY_DETAILS = {
    "uploading": "This paper is still being uploaded — try again shortly",
    "uploaded": "This paper has not been indexed yet. Index it from the upload page first.",
    "indexing": "This paper is already being indexed — try again shortly",
    "deleting": "This paper is being removed and cannot be re-indexed",
}
REINDEX_BUSY_DETAIL = "This paper is busy — try again shortly"
#: Nothing had been written: the paper keeps the index it had.
REINDEX_KEPT_DETAIL = "Re-indexing failed, so the paper keeps its existing index. Please try again."
#: Nothing had been written, but the paper was already 'failed': it had no
#: usable index to keep, so it stays failed.
REINDEX_STILL_FAILED_DETAIL = "Re-indexing failed again, so the paper is still marked as failed. Use Re-index to try again."
#: The run failed after it began replacing the vectors.
REINDEX_FAILED_DETAIL = "Re-indexing failed partway. Use Re-index to try again."


class _IndexClaim:
    """This request's claim on one paper for the length of one index run
    (app/services/paper_lifecycle.py). The token is renewed immediately
    before the paper's points are first touched, and every later status
    write is conditioned on it."""

    def __init__(self, db: Session, paper_uuid: uuid.UUID, owner_uuid: uuid.UUID, token):
        self.db = db
        self.paper_uuid = paper_uuid
        self.owner_uuid = owner_uuid
        self.token = token
        self.point_ids: list = []
        #: True once the claim was confirmed for the vector writes: from
        #: here on, this paper's previous points may already be gone.
        self.writing = False

    def confirm(self, point_ids) -> None:
        """index_one_paper's before_vector_writes hook."""
        renewed = paper_lifecycle.renew(
            self.db, self.paper_uuid, self.owner_uuid, "indexing", self.token
        )
        if renewed is None:
            raise paper_lifecycle.ClaimLost()
        self.token = renewed
        self.point_ids = list(point_ids)
        self.writing = True

    def finish(self, to_status: str, status_detail: Optional[str] = None) -> bool:
        return paper_lifecycle.transition(
            self.db,
            self.paper_uuid,
            self.owner_uuid,
            "indexing",
            self.token,
            to_status=to_status,
            status_detail=status_detail,
        )


def _failure_detail(exc: Exception) -> str:
    """Neutral wording for a failed run: a provider failure's classified
    message, anything else INDEXING_FAILED_DETAIL — never str(exc)."""
    provider_failure = classify_provider_error(exc)
    return provider_failure.message if provider_failure is not None else INDEXING_FAILED_DETAIL


def _clear_existing_points_for_paper(paper_id: str, owner_id: str) -> None:
    """Makes re-indexing a single paper idempotent (safe to retry after a
    failure) and scoped to exactly that paper's own points — this is
    NOT the same operation as the old delete_collection() bug: it only
    ever removes points matching this exact paper_id AND owner_id."""
    client.delete(
        collection_name=COLLECTION_NAME,
        points_selector=Filter(
            must=[
                FieldCondition(key="paper_id", match=MatchValue(value=paper_id)),
                FieldCondition(key="owner_id", match=MatchValue(value=owner_id)),
            ]
        ),
    )


def _build_chunks_for_paper(paper: Paper, pages: list, *, drop_references: bool = True) -> list:
    """Chunk payloads for one paper. Reference-list text is dropped first
    (app/services/reference_filter.py), so it is neither embedded nor used
    for the paper-level authors, abstract and keywords. drop_references=False
    is the indexer as it was before that rule; the retrieval eval uses it to
    reproduce its baseline, and production never passes it."""
    if drop_references:
        pages = drop_reference_text(pages)
    full_text = clean_text("\n".join(p.get("text", "") for p in pages))
    if len(full_text) < 1000:
        raise ValueError("Extracted text is too short to index")

    authors = extract_authors(full_text)
    abstract = extract_abstract(full_text)
    keywords = extract_keywords(full_text)

    owner_id = str(paper.owner_id)
    paper_id = str(paper.id)

    all_chunks = []
    for page_data in pages:
        page_number = page_data.get("page", 0)
        page_text = clean_text(page_data.get("text", ""))
        if len(page_text.strip()) < 100:
            continue

        chunks = create_chunks(page_text)
        for chunk_index, chunk in enumerate(chunks):
            all_chunks.append(
                {
                    "text": chunk,
                    "source": paper.title,
                    "paper": paper.title,
                    "paper_id": paper_id,
                    "owner_id": owner_id,
                    "authors": authors,
                    "abstract": abstract,
                    "keywords": keywords,
                    "page": page_number,
                    "total_pages": len(pages),
                    "chunk_id": chunk_index,
                    "chunk_count": len(chunks),
                }
            )

    if not all_chunks:
        raise ValueError("No valid text extracted from this PDF")

    return all_chunks


def index_one_paper(
    paper: Paper,
    before_provider_work: Optional[Callable[[], None]] = None,
    before_vector_writes: Optional[Callable[[list], None]] = None,
) -> int:
    """Fetches this paper's PDF from persistent Storage (never from
    Render's local disk), extracts/chunks/embeds it, and upserts — as a
    single all-or-nothing operation per paper. Returns points written.

    Raises on any failure; the caller is responsible for setting
    paper.status accordingly. Never leaves partial chunks in Qdrant: the
    embedding buffer is fully built in memory before Qdrant is touched
    at all, and any existing points for this paper are cleared
    immediately before the fresh upsert, not left mixed with old data.

    before_vector_writes, if given, is called with the ids of the points
    about to be written, immediately before the first write to this
    paper's points. The indexer uses it to confirm it still holds its
    claim on the paper; raising there means nothing is written.
    """
    owner_id = str(paper.owner_id)
    paper_id = str(paper.id)

    pdf_bytes = fetch_pdf(owner_id=owner_id, paper_id=paper_id)

    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
    try:
        with os.fdopen(tmp_fd, "wb") as tmp:
            tmp.write(pdf_bytes)
        pages = extract_pdf_pages(tmp_path)
    finally:
        os.remove(tmp_path)

    if not pages:
        raise ValueError("Unable to extract any pages from this PDF")

    # Cost cap D, applied once the real page count is known and BEFORE any
    # embedding call. Raised as ValueError so it travels the existing
    # per-paper failure path: this paper is marked failed with a readable
    # reason, other pending papers still index, and neither Voyage nor
    # Qdrant is touched for this one.
    max_pages = limits_config.max_pages_per_paper()
    if len(pages) > max_pages:
        raise ValueError(
            f"Document too large to index: {len(pages)} pages (limit {max_pages})"
        )

    all_chunks = _build_chunks_for_paper(paper, pages)

    max_chunks = limits_config.max_chunks_per_paper()
    if len(all_chunks) > max_chunks:
        raise ValueError(
            f"Document too large to index: {len(all_chunks)} passages (limit {max_chunks})"
        )

    # All-or-nothing: the WHOLE paper's embeddings are computed before
    # Qdrant is touched at all, so a Voyage/embedding failure — even one
    # that exhausts create_embeddings()'s own internal rate-limit
    # retries partway through — never leaves a partially-indexed paper.
    # create_embeddings() (embedder.py) handles its own token-budget
    # batching, request pacing, and rate-limit retry/backoff internally;
    # this call site does not need its own batching loop.
    texts = [item["text"] for item in all_chunks]

    # The last point at which nothing has been spent: the PDF is fetched,
    # the page and chunk caps have passed, and the very next call is the
    # embedding provider. A paper rejected by the caps above therefore
    # costs no quota, because this hook is never reached for it.
    if before_provider_work is not None:
        before_provider_work()

    embeddings = create_embeddings(texts)
    points = [
        PointStruct(
            id=str(uuid.uuid4()),
            # Voyage's embed() already returns plain Python lists (unlike
            # the previous SentenceTransformer numpy arrays), so no
            # .tolist() conversion is needed or valid here.
            vector=embedding,
            payload=item,
        )
        for item, embedding in zip(all_chunks, embeddings)
    ]

    create_collection()
    if before_vector_writes is not None:
        before_vector_writes([point.id for point in points])
    _clear_existing_points_for_paper(paper_id, owner_id)
    client.upsert(collection_name=COLLECTION_NAME, points=points)

    return len(points)


def _discard_points(point_ids: list) -> None:
    """Removes exactly the points this run wrote — never by filter, so a
    later run's points for the same paper are never touched."""
    if not point_ids:
        return
    try:
        client.delete(
            collection_name=COLLECTION_NAME,
            points_selector=PointIdsList(points=point_ids),
        )
    except Exception as exc:
        print(f"Indexing points not discarded: {type(exc).__name__}")


@router.post("/index-document")
def index_document(
    owner_id: str = Depends(precheck_index_run),
    db: Session = Depends(get_db_session),
):
    """Indexes only the CALLING user's own uploaded-but-not-yet-indexed
    papers. There is no global "index everything" behavior anymore —
    that would have crossed ownership boundaries by construction."""

    owner_uuid = uuid.UUID(owner_id)  # SQLAlchemy's Uuid columns require an actual UUID object
    pending = (
        db.query(Paper)
        .filter(Paper.owner_id == owner_uuid, Paper.status == "uploaded")
        .all()
    )

    indexed_ids = []
    failed = []

    # Nothing pending: no slot is taken and no quota is spent, because no
    # indexing run happens. Returning the same shape as before keeps the
    # "already indexed" path on the frontend unchanged.
    if not pending:
        return {
            "status": "success",
            "papers_found": 0,
            "papers_indexed": 0,
            "papers_failed": 0,
            "indexed": indexed_ids,
            "failed": failed,
        }

    # QUOTA MODEL: one INDEX_RUN unit per PAPER actually accepted for
    # provider work — not one per HTTP request. Cost scales with papers
    # embedded, so the unit must too, otherwise a single request could
    # index an unbounded batch for one unit.
    #
    # The charge sits inside index_one_paper, immediately before the first
    # embedding call, so a paper rejected by the page/chunk caps or by a
    # failed PDF fetch consumes nothing.
    #
    # Slot BEFORE quota: a caller turned away because someone else is
    # indexing has consumed nothing, so being told "busy" never costs a
    # unit of the daily allowance.
    with indexing_slot():
        skipped = []
        quota_error = None

        for paper in pending:
            # Read before anything commits: the row expires on commit, and
            # may since have been deleted.
            paper_uuid = paper.id
            paper_id = str(paper_uuid)

            # Once the allowance runs out mid-batch, the remaining papers
            # are left exactly as they were — status "uploaded", so the
            # next run picks them up — rather than marked failed, which
            # would strand them outside the pending query forever.
            if quota_error is not None:
                skipped.append(
                    {
                        "paper_id": paper_id,
                        "reason": "Daily indexing limit reached — try again tomorrow.",
                    }
                )
                continue

            # `pending` was read before this run started, and in a batch the
            # last paper is reached minutes later. Claim it only if it is
            # still 'uploaded': one a deletion has claimed, or another run
            # is already indexing, is left to that request.
            token = paper_lifecycle.claim(
                db, paper_uuid, owner_uuid, from_status="uploaded", to_status="indexing"
            )
            if token is None:
                continue

            claim = _IndexClaim(db, paper_uuid, owner_uuid, token)
            finish = claim.finish

            try:
                points_written = index_one_paper(
                    paper,
                    before_provider_work=lambda: charge_quota(
                        owner_id, limits_config.INDEX_RUN
                    ),
                    before_vector_writes=claim.confirm,
                )
            except paper_lifecycle.ClaimLost:
                # Taken over before any vector was written: nothing to undo.
                continue
            except QuotaExceeded as exc:
                # Raised by the hook above, so no embedding was requested
                # and nothing was written to Qdrant for this paper.
                finish("uploaded")
                quota_error = exc
                skipped.append(
                    {
                        "paper_id": paper_id,
                        "reason": "Daily indexing limit reached — try again tomorrow.",
                    }
                )
                continue
            except Exception as e:
                # A provider failure is recorded with neutral wording, since
                # status_detail is shown to the user; any other failure keeps
                # its existing, application-authored message.
                detail = _failure_detail(e)
                if finish("failed", detail):
                    failed.append({"paper_id": paper_id, "error": detail})
                continue

            if finish("indexed"):
                indexed_ids.append({"paper_id": paper_id, "points": points_written})
            else:
                # The claim expired while the points were being written and
                # a deletion took the paper over. Remove what this run wrote
                # so nothing outlives the paper.
                _discard_points(claim.point_ids)

        # Nothing at all got through: report it as the limit rejection it
        # is, rather than a "success" with zero papers, which the frontend
        # would read as "already indexed".
        if quota_error is not None and not indexed_ids and not failed:
            raise quota_error

    return {
        "status": "success",
        "papers_found": len(pending),
        "papers_indexed": len(indexed_ids),
        "papers_failed": len(failed),
        "indexed": indexed_ids,
        "failed": failed,
        # Additive field: papers left pending because the daily indexing
        # allowance ran out partway through this batch.
        "skipped": skipped,
    }


def _refuse_reindex(db: Session, paper_uuid: uuid.UUID, owner_uuid: uuid.UUID) -> NoReturn:
    """The paper could not be claimed, or its claim was taken over: gone,
    or another request holds it."""
    current = paper_lifecycle.current_status(db, paper_uuid, owner_uuid)
    if current is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    raise HTTPException(
        status_code=409, detail=REINDEX_BUSY_DETAILS.get(current, REINDEX_BUSY_DETAIL)
    )


@router.post("/papers/{paper_id}/reindex")
def reindex_paper(
    paper_id: str,
    owner_id: str = Depends(precheck_index_run),
    db: Session = Depends(get_db_session),
):
    """Re-indexes ONE of the caller's own papers, named by its id: its PDF
    is read again from Storage and its vectors are replaced, so a change to
    the indexer (metadata extraction, chunking, the reference filter)
    reaches a paper indexed before it, with no SQL or console.

    The same protocol and the same allowance as /index-document:
      * owner-only. The paper is looked up by its id AND the owner from the
        verified JWT; a malformed id, an unknown id and another owner's id
        all get the same 404.
      * the indexing slot is taken before anything is claimed or charged,
        so a "busy" answer costs nothing and changes nothing.
      * the paper is claimed from 'indexed' (or 'failed') to 'indexing'
        with one conditional UPDATE, so no delete, upload or other index
        run can interleave with it. While it runs the paper is not
        'indexed', so Ask and the paper page leave it out, as during its
        first index.
      * one INDEX_RUN unit is charged immediately before the first
        embedding call, by index_one_paper's own hook.
      * the claim is confirmed immediately before the paper's points are
        touched, and the paper is marked 'indexed' only under it.

    A failure before any point was touched keeps the previous index: the
    paper goes back to the status it had. Only a failure after its points
    began to be replaced marks it 'failed', which can be re-indexed here.
    """
    paper = resolve_owned_paper(db, owner_id, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")

    # Read before anything commits: the row expires on commit.
    paper_uuid, owner_uuid = paper.id, paper.owner_id
    from_status, from_detail = paper.status, paper.status_detail
    if from_status not in REINDEXABLE_STATUSES:
        raise HTTPException(
            status_code=409, detail=REINDEX_BUSY_DETAILS.get(from_status, REINDEX_BUSY_DETAIL)
        )

    with indexing_slot():
        token = paper_lifecycle.claim(
            db,
            paper_uuid,
            owner_uuid,
            from_status=from_status,
            to_status="indexing",
            status_detail=None,
        )
        if token is None:
            _refuse_reindex(db, paper_uuid, owner_uuid)

        claim = _IndexClaim(db, paper_uuid, owner_uuid, token)

        try:
            points_written = index_one_paper(
                paper,
                before_provider_work=lambda: charge_quota(owner_id, limits_config.INDEX_RUN),
                before_vector_writes=claim.confirm,
            )
        except paper_lifecycle.ClaimLost:
            # Taken over before any vector was written: nothing to undo.
            _refuse_reindex(db, paper_uuid, owner_uuid)
        except QuotaExceeded:
            # Raised before any embedding was requested: nothing was spent
            # or touched, and the paper keeps the index it had.
            claim.finish(from_status, from_detail)
            raise
        except Exception as exc:
            print(f"Re-index did not complete: {type(exc).__name__}")
            detail = _failure_detail(exc)
            if claim.writing:
                claim.finish("failed", detail)
                raise HTTPException(status_code=502, detail=REINDEX_FAILED_DETAIL)
            if from_status == "failed":
                claim.finish("failed", detail)
                raise HTTPException(status_code=502, detail=REINDEX_STILL_FAILED_DETAIL)
            claim.finish(from_status, from_detail)
            raise HTTPException(status_code=502, detail=REINDEX_KEPT_DETAIL)

        if not claim.finish("indexed"):
            # The claim expired while the points were being written and a
            # deletion took the paper over: remove exactly what this run
            # wrote, so nothing outlives the paper.
            _discard_points(claim.point_ids)
            _refuse_reindex(db, paper_uuid, owner_uuid)

    return {
        "status": "success",
        "paper_id": str(paper_uuid),
        "points": points_written,
    }
