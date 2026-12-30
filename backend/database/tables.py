# Describes the database tables.
# Each class below is one table, and each attribute is one column.
# SQLAlchemy lets us work with Python objects instead of writing SQL by hand.

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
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

# The agents of the multi-agent review (spec 08a). That file holds only names, so
# importing it here never makes a loop of imports.
from agents.review_agents import AGENT_TASK_STOP_REASONS, MOST_RESUMES, REVIEW_AGENTS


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
    # Pages whose hidden text (white, tiny, invisible, covered...) was removed before
    # the text was saved (spec 10b, R4). Documents read before that keep [].
    pages_with_hidden_text: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, server_default="{}"
    )
    # Scanned pages read by OCR, and scanned pages that were not read: skipped,
    # OCR unavailable or too large (spec 03a, R9). Documents read before that keep [].
    pages_read_by_ocr: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, server_default="{}"
    )
    pages_without_ocr: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, server_default="{}"
    )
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


class FigureCorrectionRow(Base):
    """A figure an analyst entered by hand (spec 17). A row is never changed, except that
    removed_at is filled in when a newer one replaces it or the analyst takes it back."""

    __tablename__ = "figure_corrections"
    __table_args__ = (
        CheckConstraint("currency IN ('AED', 'USD')", name="ck_figure_corrections_currency"),
        CheckConstraint(
            "char_length(reason) BETWEEN 3 AND 500", name="ck_figure_corrections_reason"
        ),
        # Only one correction of a figure counts at a time. It also finds a case's rows fast.
        Index(
            "uq_figure_corrections_active",
            "case_id",
            "figure_name",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id", ondelete="CASCADE"))
    # One of the names in FIGURES (pdf/figures.py), such as "short_term_debt".
    figure_name: Mapped[str] = mapped_column(String(50))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3))
    # The day of a balance sheet figure, or the last day of the full year.
    period_end: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(Text)
    # Set in Python, so the row never has to be read back after the save.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Empty while this correction counts.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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

# Every way a run can end (spec 07 R4, then spec 08a R30). agents/loop.py uses the
# same list (STOP_REASONS). The migrations write the same names into their check by hand.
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
    # Spec 08a, multi-agent review: one agent stopped, or the critic refused three drafts.
    "agent_stopped",
    "critic_rounds",
    # The case used its daily token budget (spec 11b).
    "case_budget",
    # The model provider's daily quota is used up (Gemini's free tier).
    "model_quota",
)

# The kinds of run: spec 07's single memo agent, or spec 08a's team of agents.
RUN_KINDS = ("single", "review")

# The agent of every step: spec 07's single agent, or one of the review's agents.
STEP_AGENTS = ("memo_agent",) + tuple(REVIEW_AGENTS)

# The statuses of one agent's execution in a review (agent_tasks).
AGENT_TASK_STATUSES = ("running", "completed", "stopped", "skipped")

# The four tables of LangGraph's PostgreSQL checkpointer (spec 08b). Our migration
# creates them from frozen SQL; they have no model here, so `alembic check` skips them.
CHECKPOINT_TABLES = ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes")


# Builds "'a', 'b', 'c'" for an SQL "IN (...)" check.
def sql_list(values) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


class AgentRunRow(Base):
    """One run for one case: the single memo agent ("single", spec 07) or the team of
    agents ("review", spec 08a). It ends with exactly one stop reason."""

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
        CheckConstraint(f"kind IN ({sql_list(RUN_KINDS)})", name="ck_agent_runs_kind"),
        # NULL passes an "IN" check, so a run that did not stop at an agent is allowed.
        CheckConstraint(
            f"stopped_agent IN ({sql_list(REVIEW_AGENTS)})",
            name="ck_agent_runs_stopped_agent",
        ),
        # The stopped agent is named exactly when the reason is "agent_stopped".
        CheckConstraint(
            "(stopped_agent IS NOT NULL) = coalesce(stop_reason = 'agent_stopped', false)",
            name="ck_agent_runs_stopped_agent_reason",
        ),
        # Spec 08b: a review is resumed at most MOST_RESUMES times.
        CheckConstraint(
            f"resumes >= 0 AND resumes <= {MOST_RESUMES}",
            name="ck_agent_runs_resumes",
        ),
        CheckConstraint("claims >= 0", name="ck_agent_runs_claims"),
        # Only a review has a lease, a resume or a claim; a single run never does.
        CheckConstraint(
            "kind = 'review' OR (lease_token IS NULL AND lease_until IS NULL "
            "AND resumes = 0 AND claims = 0)",
            name="ck_agent_runs_lease_kind",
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
    # Deleting a case deletes its runs (and through them, their steps, tasks and memos).
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id", ondelete="CASCADE"))
    # "single" (spec 07) or "review" (spec 08a). Older runs are all "single".
    kind: Mapped[str] = mapped_column(String(10), default="single", server_default="single")
    # "queued", "running", "completed" or "stopped".
    status: Mapped[str] = mapped_column(String(20), default="queued")
    # Empty while queued or running.
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    # The review agent that stopped the run; set only for the reason "agent_stopped".
    stopped_agent: Mapped[str | None] = mapped_column(String(40))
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
    # Spec 08b, reviews only. The job that holds lease_token may write the run;
    # it renews lease_until with every write. Both are never shown by the API.
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How many times a resume job really started (0 to MOST_RESUMES).
    resumes: Mapped[int] = mapped_column(default=0, server_default="0")
    # How many times the review sweep claimed the run (internal, never in the API).
    claims: Mapped[int] = mapped_column(default=0, server_default="0")

    # run.steps gives the steps in order. The database deletes them with the run.
    steps: Mapped[list["AgentStepRow"]] = relationship(
        order_by="AgentStepRow.step_number",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AgentStepRow(Base):
    """One model call of a run: the agent that made it, the tool it chose, the outcome
    and a short summary. Never the page text (R14)."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        CheckConstraint("step_number >= 1", name="ck_agent_steps_step_number"),
        CheckConstraint(
            "outcome IN ('ok', 'tool_error', 'refused', 'repeated', 'stopped', 'model_error')",
            name="ck_agent_steps_outcome",
        ),
        CheckConstraint(f"agent IN ({sql_list(STEP_AGENTS)})", name="ck_agent_steps_agent"),
        CheckConstraint("execution >= 1", name="ck_agent_steps_execution"),
        # Each agent counts its own steps, in each of its executions (spec 08a).
        UniqueConstraint(
            "run_id", "agent", "execution", "step_number", name="uq_agent_steps_run_step"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    # "memo_agent" for a single run, else the review agent that made this step.
    agent: Mapped[str] = mapped_column(
        String(40), default="memo_agent", server_default="memo_agent"
    )
    # Which execution of the agent (the writer runs again when the critic sends it back).
    execution: Mapped[int] = mapped_column(default=1, server_default="1")
    # Counted from 1, for each agent and execution.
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


class AgentTaskRow(Base):
    """One execution of one agent of a review (spec 08a): when it started and ended,
    why it ended, and what it used. The trace that shows the analysts ran together."""

    __tablename__ = "agent_tasks"
    __table_args__ = (
        CheckConstraint(f"agent IN ({sql_list(REVIEW_AGENTS)})", name="ck_agent_tasks_agent"),
        CheckConstraint("execution >= 1", name="ck_agent_tasks_execution"),
        UniqueConstraint(
            "run_id", "agent", "execution", name="uq_agent_tasks_run_agent_execution"
        ),
        CheckConstraint(
            f"status IN ({sql_list(AGENT_TASK_STATUSES)})", name="ck_agent_tasks_status"
        ),
        CheckConstraint(
            f"stop_reason IN ({sql_list(AGENT_TASK_STOP_REASONS)})",
            name="ck_agent_tasks_stop_reason",
        ),
        # A running task has no reason and no end time; an ended task has both.
        CheckConstraint(
            "(status = 'running') = (stop_reason IS NULL)",
            name="ck_agent_tasks_reason_when_running",
        ),
        CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)",
            name="ck_agent_tasks_finished_when_running",
        ),
        # "completed" and "skipped" each have the reason of the same name. Every other
        # reason (also the critic's "sent_back" and "critic_rounds") is "stopped".
        CheckConstraint(
            "(status = 'completed') = coalesce(stop_reason = 'completed', false)",
            name="ck_agent_tasks_completed_reason",
        ),
        CheckConstraint(
            "(status = 'skipped') = coalesce(stop_reason = 'skipped', false)",
            name="ck_agent_tasks_skipped_reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Deleting a run deletes its tasks.
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    agent: Mapped[str] = mapped_column(String(40))
    # 1 for the first execution of this agent in the run, then 2, 3, ...
    execution: Mapped[int]
    # "running", "completed", "stopped" or "skipped".
    status: Mapped[str] = mapped_column(String(20))
    # Empty while running.
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    steps_used: Mapped[int] = mapped_column(default=0, server_default="0")
    step_budget: Mapped[int] = mapped_column(default=0, server_default="0")
    tokens_in: Mapped[int] = mapped_column(default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(default=0, server_default="0")
    # From this execution's first successful model call. Empty for the critic
    # (Python, no model) and for a skipped agent.
    model: Mapped[str | None] = mapped_column(String)
    prompt_version: Mapped[str | None] = mapped_column(String)
    # The database clock, so the start and end of parallel agents can be compared.
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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


# ---------- Eval history (spec 09a) ----------
#
# Every eval run (evals/run.py) leaves one eval_runs row and one eval_scores row per
# metric, so scores can be followed over time. The gate itself compares with the
# committed file evals/baseline.json, not with these tables.


class EvalRunRow(Base):
    """One run of evals/run.py: which suites, with which prompts, models and commit."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint("finished_at >= started_at", name="ck_eval_runs_times"),
        CheckConstraint("duration_seconds >= 0", name="ck_eval_runs_duration"),
        CheckConstraint(
            "git_commit IS NULL OR git_commit ~ '^[0-9a-f]{40}$'",
            name="ck_eval_runs_git_commit",
        ),
        CheckConstraint(
            "provider IN ('mock', 'ollama', 'gemini')", name="ck_eval_runs_provider"
        ),
        CheckConstraint("cardinality(suites) > 0", name="ck_eval_runs_suites"),
        CheckConstraint(
            "rows_passed >= 0 AND rows_passed <= rows_total", name="ck_eval_runs_rows"
        ),
        CheckConstraint(
            "gate_result IS NULL OR gate_result IN ('pass', 'fail', 'error')",
            name="ck_eval_runs_gate_result",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[Decimal] = mapped_column(Numeric(10, 1))
    # Empty when git was not available.
    git_commit: Mapped[str | None] = mapped_column(String(40))
    git_dirty: Mapped[bool | None]
    provider: Mapped[str] = mapped_column(String(20))
    llm_model: Mapped[str] = mapped_column(String(100))
    embedding_model: Mapped[str] = mapped_column(String(100))
    # The version of every prompt that was loaded, such as {"explain_ratio": 1}.
    prompt_versions: Mapped[dict] = mapped_column(JSONB)
    suites: Mapped[list[str]] = mapped_column(ARRAY(String(30)))
    full_run: Mapped[bool]
    # False when LLM_PROMPTS_FOLDER pointed at another folder (the gate's proof).
    prompts_folder_default: Mapped[bool]
    # Seconds per suite, such as {"ask": 41.2}.
    suite_seconds: Mapped[dict] = mapped_column(JSONB)
    rows_passed: Mapped[int]
    rows_total: Mapped[int]
    # True when every row passed and no suite failed with an error.
    passed: Mapped[bool]
    # "pass", "fail" or "error" from the gate; empty when the gate did not run.
    gate_result: Mapped[str | None] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EvalScoreRow(Base):
    """One metric of one eval run, such as ask/citation_accuracy 0.7647 ("13 of 17")."""

    __tablename__ = "eval_scores"
    __table_args__ = (
        UniqueConstraint("run_id", "suite", "metric", name="uq_eval_scores_run_suite_metric"),
        CheckConstraint("suite ~ '^[a-z0-9_]+$'", name="ck_eval_scores_suite"),
        CheckConstraint("metric ~ '^[a-z0-9_]+$'", name="ck_eval_scores_metric"),
        # Numeric(12, 4) already refuses an infinite value (numeric field overflow);
        # the checks catch NaN, which it accepts.
        CheckConstraint(
            "value NOT IN ('NaN', 'Infinity', '-Infinity')", name="ck_eval_scores_value_finite"
        ),
        CheckConstraint(
            "pass_mark NOT IN ('NaN', 'Infinity', '-Infinity')",
            name="ck_eval_scores_pass_mark_finite",
        ),
        # A score has a pass or fail exactly when it has a pass mark.
        CheckConstraint(
            "(pass_mark IS NULL) = (passed IS NULL)", name="ck_eval_scores_passed"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True
    )
    suite: Mapped[str] = mapped_column(String(30))
    metric: Mapped[str] = mapped_column(String(60))
    value: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    pass_mark: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    # A short text such as "13 of 17".
    detail: Mapped[str] = mapped_column(String(100))
    higher_is_better: Mapped[bool]
    # Whether the value reached its pass mark; empty without a pass mark.
    passed: Mapped[bool | None]


# ---------- Audit log (spec 02b) ----------

# The fixed action words of the audit log (spec 02b, R2). The migration writes the same
# list by hand.
AUDIT_ACTIONS = [
    "case_created",
    "document_uploaded",
    "document_deleted",
    "explanation_asked",
    "question_asked",
    "memo_run_started",
    "review_run_started",
    "memo_edited",
    "memo_approved",
    "memo_rejected",
    "figure_corrected",
    "correction_removed",
    "case_deleted",
]


def quoted_list(values: list) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


class AuditEventRow(Base):
    """One action on a case. Append-only: a trigger refuses UPDATE and DELETE (R4).

    case_id is not a foreign key on purpose: the history outlives the case.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_audit_events_seq"),
        CheckConstraint("actor = 'analyst'", name="ck_audit_events_actor"),
        CheckConstraint(
            f"action IN ({quoted_list(AUDIT_ACTIONS)})", name="ck_audit_events_action"
        ),
        CheckConstraint("char_length(detail) <= 255", name="ck_audit_events_detail_length"),
        Index("ix_audit_events_case_seq", "case_id", "seq"),
    )

    # Set in Python, so the id is known before the insert.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # The order of the events: the database counts up by itself.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    case_id: Mapped[UUID]
    # The moment of the insert itself, not the start of the transaction.
    happened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    # Always "analyst": there is no login.
    actor: Mapped[str] = mapped_column(Text, default="analyst")
    action: Mapped[str] = mapped_column(Text)
    # The case, document, run or memo the action was about.
    subject_id: Mapped[UUID | None]
    # A short note: a file name, a ratio and its outcome, an ask's status or a reviewer.
    detail: Mapped[str | None] = mapped_column(Text)
