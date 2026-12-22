# Describes the database tables.
# Each class below is one table, and each attribute is one column.
# SQLAlchemy lets us work with Python objects instead of writing SQL by hand.

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# Every table class is built on Base, so SQLAlchemy knows about all of them.
class Base(DeclarativeBase):
    pass


class CaseRow(Base):
    """The credit_cases table. The checks repeat the API rules as a last line of defence."""

    __tablename__ = "credit_cases"
    __table_args__ = (
        CheckConstraint("requested_amount > 0", name="ck_credit_cases_amount_positive"),
        CheckConstraint("currency IN ('AED', 'USD')", name="ck_credit_cases_currency"),
        CheckConstraint("status IN ('draft')", name="ck_credit_cases_status"),
        CheckConstraint("loan_months BETWEEN 1 AND 360", name="ck_credit_cases_loan_months"),
        CheckConstraint("interest_rate BETWEEN 0 AND 100", name="ck_credit_cases_interest_rate"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_name: Mapped[str] = mapped_column(String(200))
    # Numeric(14, 2) means up to 14 digits, 2 of them after the decimal point.
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    # Both are empty for cases created before these columns existed. The API requires them.
    loan_months: Mapped[int | None]
    # Percent per year: 8.00 means 8%.
    interest_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # Every new case starts as a draft.
    status: Mapped[str] = mapped_column(String(20), default="draft")
    # The database fills in the current time by itself.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentRow(Base):
    """An uploaded PDF. The original file is kept so its text can always be re-checked."""

    __tablename__ = "case_documents"
    __table_args__ = (
        # The same file cannot be saved twice in one case.
        UniqueConstraint("case_id", "sha256", name="uq_case_documents_case_file"),
        CheckConstraint(
            "status IN ('queued', 'processing', 'ready', 'failed')",
            name="ck_case_documents_status",
        ),
        CheckConstraint(
            "search_status IN ('waiting', 'indexing', 'indexed', 'failed')",
            name="ck_case_documents_search_status",
        ),
        # Chunks point at (document id, case id) together, so a chunk can never
        # carry another case's id. That link needs this pair to be unique.
        UniqueConstraint("id", "case_id", name="uq_case_documents_id_case"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # A foreign key is a link: this document belongs to that case.
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id"))
    filename: Mapped[str] = mapped_column(String(255))
    # A fingerprint of the file. Two identical files have the same fingerprint.
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    # Empty until the background job has read the pages.
    page_count: Mapped[int | None]
    # Pages that are probably scans, so nobody mistakes "no text" for "nothing there".
    pages_without_text: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    # ponytail: files live in PostgreSQL; move to object storage if the database gets large.
    # Deferred: loaded only when asked for, so listing documents stays fast.
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Background processing (spec 04).
    # "queued": waiting for the worker. "processing": the worker is reading the pages.
    # "ready": pages are saved. "failed": the file could not be read, see error.
    # A new upload starts as "queued". Rows that existed before this column
    # were already read, so the database default is "ready".
    status: Mapped[str] = mapped_column(
        String(20), default="queued", server_default="ready"
    )
    # Why processing failed, in one short sentence (at most 300 characters).
    error: Mapped[str | None] = mapped_column(String(300))
    # When the pages were saved.
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How many times the worker has started reading this file.
    tries: Mapped[int] = mapped_column(default=0, server_default="0")
    # When status last changed. The sweep uses it to find jobs that got stuck.
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Search index (spec 05). Filled by a separate job, so ratios never wait for it.
    # "waiting": not indexed yet. "indexing": the job is working on it.
    # "indexed": the chunks are saved. "failed": see search_error.
    search_status: Mapped[str] = mapped_column(
        String(20), default="waiting", server_default="waiting"
    )
    # Why indexing failed, in one short sentence (at most 300 characters).
    search_error: Mapped[str | None] = mapped_column(String(300))
    # How many times the index job has started embedding this document.
    search_tries: Mapped[int] = mapped_column(default=0, server_default="0")
    # When search_status last changed. The index sweep uses it to find stuck jobs.
    search_status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The embedding model of the last "indexed" or "failed" result.
    search_model: Mapped[str | None] = mapped_column(String(100))
    # How many chunks were saved. Empty until the document is indexed.
    chunk_count: Mapped[int | None]
    # When the chunks were saved.
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # document.pages gives all the pages of this document, in order.
    # cascade: when a document is deleted, its pages are deleted with it.
    # passive_deletes: let the database delete the pages (ON DELETE CASCADE),
    # so a delete never fights with a background job that is saving pages.
    pages: Mapped[list["PageRow"]] = relationship(
        order_by="PageRow.page_number",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # document.chunks gives the search pieces of this document.
    # The database deletes them with the document (ON DELETE CASCADE).
    chunks: Mapped[list["ChunkRow"]] = relationship(
        order_by="ChunkRow.chunk_index",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class PageRow(Base):
    """The text of one page, so later answers can cite the exact page."""

    __tablename__ = "document_pages"

    # Document id and page number together identify one page.
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("case_documents.id", ondelete="CASCADE"), primary_key=True
    )
    page_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    text: Mapped[str] = mapped_column(Text)


# The size of one embedding vector (nomic-embed-text and the mock both give 768 numbers).
EMBEDDING_DIMENSIONS = 768

# The words a chunk can be found by: the section heading counts more (weight A)
# than the text (weight B). PostgreSQL works this out and keeps it up to date.
SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english', coalesce(section, '')), 'A') || "
    "setweight(to_tsvector('english', text), 'B')"
)


class ChunkRow(Base):
    """A small piece of one page, with its embedding, so a search can cite file and page."""

    __tablename__ = "chunks"
    __table_args__ = (
        # The chunk's document must belong to the chunk's case (hard rule 5).
        ForeignKeyConstraint(
            ["document_id", "case_id"],
            ["case_documents.id", "case_documents.case_id"],
            name="fk_chunks_document_case",
            ondelete="CASCADE",
        ),
        UniqueConstraint("document_id", "chunk_index", name="uq_chunks_document_index"),
        CheckConstraint("page_number >= 1", name="ck_chunks_page_number"),
        CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index"),
        CheckConstraint(
            "char_length(text) BETWEEN 1 AND 1000", name="ck_chunks_text_length"
        ),
        # Search by meaning: an HNSW index with cosine distance.
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        # Search by keywords: a GIN index on the words.
        Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
        # Every search reads one case and one model.
        Index("ix_chunks_case_model", "case_id", "embedding_model"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID]
    case_id: Mapped[UUID]
    page_number: Mapped[int]
    # The place of this chunk in its document, counted from 0.
    chunk_index: Mapped[int]
    # The heading the chunk falls under. Empty before the page's first heading.
    section: Mapped[str | None] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # Vectors of two models cannot be compared, so each chunk names its model.
    embedding_model: Mapped[str] = mapped_column(String(100))
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(SEARCH_VECTOR_SQL, persisted=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# ---------------------------------------------------------------------------
# The agent and the credit memo (spec 07)
# ---------------------------------------------------------------------------

# Every way a run can end (R4). agents/loop.py uses the same list (STOP_REASONS).
# The migration writes the same names into its check by hand.
AGENT_STOP_REASONS = (
    "completed",
    "finished_incomplete",
    "no_ratio_value",
    "step_budget",
    "no_progress",
    "repeated_tool_call",
    "timeout",
    "token_budget",
    "model_unavailable",
    "model_output_unusable",
    "queue_unavailable",
    "interrupted",
    "error",
)


# Builds "'a', 'b', 'c'" for an SQL "IN (...)" check.
def sql_list(values) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


class AgentRunRow(Base):
    """One run of the memo agent for one case. It ends with exactly one stop reason."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'stopped')",
            name="ck_agent_runs_status",
        ),
        CheckConstraint(
            f"stop_reason IN ({sql_list(AGENT_STOP_REASONS)})",
            name="ck_agent_runs_stop_reason",
        ),
        # An ended run has a reason; a queued or running run has none.
        CheckConstraint(
            "(status IN ('completed', 'stopped')) = (stop_reason IS NOT NULL)",
            name="ck_agent_runs_reason_when_ended",
        ),
        # "completed" is the status exactly when "completed" is the reason.
        # coalesce: "NULL = 'completed'" is NULL, which a check would let through.
        CheckConstraint(
            "(status = 'completed') = coalesce(stop_reason = 'completed', false)",
            name="ck_agent_runs_completed_reason",
        ),
        # A memo points at (run id, case id) together, so this pair must be unique.
        UniqueConstraint("id", "case_id", name="uq_agent_runs_id_case"),
        # At most one queued or running run per case. Two "Draft" clicks at the
        # same moment: the database lets only one of them in.
        Index(
            "uq_agent_runs_one_active",
            "case_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Deleting a case deletes its runs (and through them, their steps and memos).
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id", ondelete="CASCADE"))
    # "queued", "running", "completed" or "stopped".
    status: Mapped[str] = mapped_column(String(20), default="queued")
    # Empty while queued or running.
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    # 32 hex characters; every log line of the run carries it.
    trace_id: Mapped[str] = mapped_column(String(32))
    # From the first successful model call.
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(50))
    # Saved after every step, so the screen shows them while the run goes on.
    steps_used: Mapped[int] = mapped_column(default=0, server_default="0")
    step_budget: Mapped[int]
    tokens_in: Mapped[int] = mapped_column(default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When status last changed. The sweep uses it to find runs whose worker died.
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # run.steps gives the steps in order. The database deletes them with the run.
    steps: Mapped[list["AgentStepRow"]] = relationship(
        order_by="AgentStepRow.step_number",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AgentStepRow(Base):
    """One model call of a run: the tool it chose, the outcome and a short summary.
    Never the page text (R14)."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        CheckConstraint("step_number >= 1", name="ck_agent_steps_step_number"),
        CheckConstraint(
            "outcome IN ('ok', 'tool_error', 'refused', 'repeated', 'stopped', 'model_error')",
            name="ck_agent_steps_outcome",
        ),
        UniqueConstraint("run_id", "step_number", name="uq_agent_steps_run_step"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    # Counted from 1.
    step_number: Mapped[int]
    # Both empty when the model gave no usable action (outcome "model_error").
    tool: Mapped[str | None] = mapped_column(String(40))
    arguments: Mapped[dict | None] = mapped_column(JSONB)
    outcome: Mapped[str] = mapped_column(String(20))
    progress: Mapped[bool]
    # Counts, file names, pages and problems. Never page or chunk text.
    summary: Mapped[dict] = mapped_column(JSONB)
    tokens_in: Mapped[int]
    tokens_out: Mapped[int]
    attempts: Mapped[int]
    latency_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MemoRow(Base):
    """The credit memo of one completed run: a draft until a person approves or rejects it."""

    __tablename__ = "memos"
    __table_args__ = (
        # The memo's run must belong to the memo's case (hard rule 5).
        ForeignKeyConstraint(
            ["run_id", "case_id"],
            ["agent_runs.id", "agent_runs.case_id"],
            name="fk_memos_run_case",
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", name="uq_memos_run"),
        CheckConstraint(
            "status IN ('draft', 'approved', 'rejected')", name="ck_memos_status"
        ),
        CheckConstraint("version >= 1", name="ck_memos_version"),
        # The frozen text exists exactly when the memo is approved.
        CheckConstraint(
            "(status = 'approved') = (approved_sections IS NOT NULL)",
            name="ck_memos_approved_sections",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID]
    run_id: Mapped[UUID]
    # "draft", "approved" or "rejected". Approved and rejected memos never change again.
    status: Mapped[str] = mapped_column(String(20), default="draft")
    # Goes up by 1 with every edit, so two people editing at once are noticed.
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    # The three sections: [{"section", "claims": [{"template", "citations"}]}].
    sections: Mapped[list] = mapped_column(JSONB)
    # The rendered text at approval: {"sections", "citations", "notes"}. Empty until then.
    approved_sections: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # memo.approvals gives its history, oldest first (then by version, never by a random id).
    # The database deletes it with the memo.
    approvals: Mapped[list["MemoApprovalRow"]] = relationship(
        order_by="[MemoApprovalRow.created_at, MemoApprovalRow.memo_version]",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class MemoApprovalRow(Base):
    """One action of a person on a memo: an edit, the approval or the rejection."""

    __tablename__ = "memo_approvals"
    __table_args__ = (
        CheckConstraint(
            "action IN ('edited', 'approved', 'rejected')", name="ck_memo_approvals_action"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    memo_id: Mapped[UUID] = mapped_column(ForeignKey("memos.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(20))
    # The name the analyst typed (there is no login).
    reviewer: Mapped[str] = mapped_column(String(100))
    comment: Mapped[str | None] = mapped_column(String(1000))
    # The version the action produced (an edit) or acted on (approve, reject).
    memo_version: Mapped[int]
    # The sections before an edit. Empty for approve and reject.
    sections_before: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
