"""
SQLAlchemy models matching backend/migrations/0001_core_schema.sql.
Keep these two in sync by hand — there is no migration-generation tool
wired up in this project yet.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    JSON,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()

# Uuid/JSON (plain sqlalchemy, not sqlalchemy.dialects.postgresql) are
# cross-dialect: native uuid/jsonb on Postgres in production, but also
# usable against an in-memory SQLite engine for fully offline testing of
# the ownership logic before any real database exists.

PAPER_STATUSES = ("uploading", "uploaded", "indexing", "indexed", "failed", "deleting")

CHAT_ROLES = ("user", "assistant")


def _utcnow():
    return datetime.now(timezone.utc)


class Paper(Base):
    __tablename__ = "papers"

    id = Column(Uuid, primary_key=True)
    owner_id = Column(Uuid, nullable=False, index=True)
    title = Column(Text, nullable=False)
    # The title read from the PDF, shown in place of the file name in
    # `title` (migration 0008). NULL: not looked for yet. '': looked for,
    # none found. Never used as an identity: see title_extractor.py.
    display_title = Column(Text, nullable=True)
    content_hash = Column(String(64), nullable=False)
    storage_path = Column(Text, nullable=False)
    file_size_bytes = Column(BigInteger, nullable=False)
    status = Column(String(20), nullable=False, default="uploading")
    status_detail = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class Report(Base):
    __tablename__ = "reports"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id = Column(Uuid, nullable=False, index=True)
    query = Column(Text, nullable=False)
    report_markdown = Column(Text, nullable=False)
    citations = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    # UNIQUE in Postgres (migration 0003): exactly one active session per
    # owner, which is what makes the session upsert deterministic.
    owner_id = Column(Uuid, nullable=False, index=True, unique=True)
    current_topic = Column(Text, nullable=True)
    current_paper_id = Column(
        Uuid, ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    )
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ChatMessage(Base):
    """Durable turn-by-turn chat history (migration 0003).

    Replaces the in-process UserMemory.chat_history list as the source of
    truth. Nothing reads or writes this yet — the persistence wiring in
    ask_stream.py is a later D2 step.
    """

    __tablename__ = "chat_messages"

    # No standalone index on session_id: migration 0003 provides the
    # composite chat_messages_session_created_idx (session_id, created_at),
    # which already serves session lookups as a leftmost-prefix match.
    # A separate single-column index would be redundant.
    __table_args__ = (
        Index("chat_messages_session_created_idx", "session_id", "created_at"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id = Column(
        Uuid, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # Denormalised from chat_sessions so every read can filter by owner
    # directly, with no join — matching the explicit WHERE owner_id
    # pattern used everywhere else — and so the RLS policy can be written
    # against this table alone.
    owner_id = Column(Uuid, nullable=False, index=True)
    role = Column(String(16), nullable=False)  # one of CHAT_ROLES
    content = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class UsageCounter(Base):
    """Durable per-user daily usage counters (migration 0004).

    One row per (owner_id, day, metric); the composite primary key is
    also the only index the lookup needs. `day` is a UTC date computed in
    Python, never from the database clock, so PostgreSQL and the offline
    SQLite harness agree on when a day rolls over.

    Rows are written exclusively by the conditional UPSERT in
    app/core/quota.py — never by the ORM — so that the increment stays a
    single atomic statement. This model exists so the table is visible to
    Base.metadata (tests create it) and so the schema is documented in
    the same place as its siblings.

    Deletion is by cascade from auth.users only: the application never
    deletes counters, which is why the app role is granted no DELETE on
    this table (see migration 0004).
    """

    __tablename__ = "usage_counters"

    owner_id = Column(Uuid, primary_key=True)
    day = Column(Date, primary_key=True)
    metric = Column(String(40), primary_key=True)
    count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PaperIntelligenceRow(Base):
    """One current structured Paper Intelligence object per owned paper
    (migration 0005).

    Named ...Row rather than PaperIntelligence because that name is
    already taken, by the Pydantic model in
    app/services/intelligence_schema.py that defines what may go in the
    `intelligence` column. Keeping them distinct means `PaperIntelligence`
    unambiguously means "the validated object" everywhere in the
    codebase, and a module can import both without aliasing.

    `intelligence` is the serialized, ALREADY-VALIDATED object. Plain
    JSON here and jsonb in the migration — the same split reports.citations
    uses, so the column is native jsonb in production and still works
    against the offline SQLite harness.

    No index=True on owner_id: the UNIQUE(owner_id, paper_id) constraint
    is backed by an index with owner_id leftmost, so a second one would
    be redundant. Kept in step with 0005, which omits it for that reason.
    """

    __tablename__ = "paper_intelligence"

    __table_args__ = (
        UniqueConstraint(
            "owner_id", "paper_id", name="paper_intelligence_owner_paper_key"
        ),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    # No ForeignKey to auth.users: that table is Supabase-managed and is
    # not part of Base.metadata. The migration declares the real FK; this
    # matches every other owner_id column in this file.
    owner_id = Column(Uuid, nullable=False)
    paper_id = Column(
        Uuid, ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    intelligence = Column(JSON, nullable=False)
    # When the MODEL produced the object, as opposed to when the row was
    # written. Supplied by the caller, never defaulted from the database
    # clock, for the same reason usage_counters.day is not now()::date.
    generated_at = Column(DateTime(timezone=True), nullable=False)
    model = Column(Text, nullable=False)
    schema_version = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class PaperRelationshipRow(Base):
    """One generated cross-paper relationship analysis per unordered pair
    of a single owner's papers (migration 0006).

    Named ...Row for the same reason PaperIntelligenceRow is: the name
    `PaperRelationship` already belongs to the Pydantic model in
    app/services/relationship_schema.py that defines what may go in the
    `relationship` column, and a module must be able to import both
    without aliasing either.

    `relationship` is the serialized, ALREADY-VALIDATED object. Plain JSON
    here and jsonb in the migration — the same split reports.citations and
    paper_intelligence.intelligence use, so the column is native jsonb in
    production and still works against the offline SQLite harness.

    The CHECK is the load-bearing part: `paper_a_id < paper_b_id` makes
    (A,B) and (B,A) one row rather than two, and forbids a paper being
    related to itself, in one constraint. It lives in the database rather
    than only in the store because it is an invariant about stored rows.
    SQLite enforces CHECK constraints too, so the offline suite exercises
    the real rule.

    No index=True on owner_id: the UniqueConstraint is backed by an index
    with owner_id leftmost, so a second one would be redundant. Kept in
    step with 0006, which omits it for that reason.
    """

    __tablename__ = "paper_relationships"

    __table_args__ = (
        CheckConstraint(
            "paper_a_id < paper_b_id", name="paper_relationships_canonical_pair"
        ),
        UniqueConstraint(
            "owner_id",
            "paper_a_id",
            "paper_b_id",
            name="paper_relationships_owner_pair_key",
        ),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    # No ForeignKey to auth.users: that table is Supabase-managed and is
    # not part of Base.metadata. The migration declares the real FK; this
    # matches every other owner_id column in this file.
    owner_id = Column(Uuid, nullable=False)
    paper_a_id = Column(
        Uuid, ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    paper_b_id = Column(
        Uuid, ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    relationship = Column(JSON, nullable=False)
    # Source provenance: the generated_at of the two paper_intelligence
    # rows this analysis was derived from, so a re-analysed paper makes the
    # relationship detectably stale. Oriented to the CANONICAL ids —
    # paper_a_generated_at belongs to paper_a_id — matching the jsonb's own
    # cites_a/cites_b orientation. NOT NULL: a relationship whose
    # provenance is unknown cannot be checked for staleness at all.
    paper_a_generated_at = Column(DateTime(timezone=True), nullable=False)
    paper_b_generated_at = Column(DateTime(timezone=True), nullable=False)
    # When the RELATIONSHIP generation began, as opposed to when the row
    # was written or when its sources were produced. Supplied by the
    # caller, never defaulted from the database clock, for the same reason
    # usage_counters.day is not now()::date.
    generated_at = Column(DateTime(timezone=True), nullable=False)
    model = Column(Text, nullable=False)
    schema_version = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
