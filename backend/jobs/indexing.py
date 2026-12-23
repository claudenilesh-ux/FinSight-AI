# The search index job: cut a ready document's pages into chunks, turn them into
# vectors through the LLM gateway and save them (spec 05, R10 to R14).
#
# It runs after the reading job (jobs/documents.py) and never changes "status",
# so ratios never wait for it or fail because of it. Its own columns are
# search_status, search_tries, search_error, search_model, chunk_count and indexed_at.
#
# ctx is arq's job context, a dict:
#   "settings"   JobSettings (jobs/settings.py)
#   "indexing"   the worker's shared IndexingTurn (below); tests may leave it out
#   "embedder"   optional: tests put a different embedding provider here
#   "redis"      the queue connection (arq adds it; the sweep needs it)
#   "job_id"     arq's job id, "index-document:<uuid>", used as the trace id
#
# The database steps use the normal sync session in asyncio.to_thread,
# so they never block the event loop that runs the other jobs.

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

from arq import Retry
from psycopg.errors import QueryCanceled
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import DataError, SQLAlchemyError
from sqlalchemy.orm import Session

from ai.gateway import WRONG_SIZE, ModelOutputError, embed_texts
from ai.providers import Embedder, get_embedder
from database.connection import engine
from database.tables import EMBEDDING_DIMENSIONS, ChunkRow, DocumentRow, PageRow
from jobs.documents import DocumentGone, job_settings, lock_document, run_write
from jobs.queue import INDEX_DOCUMENT, index_job_id_for
from jobs.settings import JobSettings
from jobs.time_limits import BATCH_DEADLINE_SECONDS, worker_lock_seconds
from rag.chunking import ChunkDraft, embedding_input, make_chunks

logger = logging.getLogger("jobs")

# Texts per embedding request (the gateway takes at most 16).
BATCH_SIZE = 16
# The most embedding requests one worker sends at once.
EMBEDDING_REQUESTS_AT_ONCE = 2
# A job that finds the turn busy comes back after 15 s plus 0 to 5 s at random,
# so jobs that collided once do not all come back at the same moment again.
INDEX_BUSY_RETRY_SECONDS = 15
INDEX_BUSY_RETRY_SPREAD_SECONDS = 5
# arq counts every Retry as a try, also the busy-turn ones, so this job gets a high cap.
# The document's own search_tries (MOST_SEARCH_TRIES) decides when indexing has failed.
INDEX_ARQ_MOST_TRIES = 500
# The most chunks one document may have (bounds the embedding work).
MOST_CHUNKS = 3000
# Chunks are sent to the database in parts of this many, all in one transaction. The search
# index makes each row slow, and one query has a time limit (worker.py, startup).
CHUNKS_PER_QUERY = 200
MOST_SEARCH_TRIES = 3
# Wait this long before trying again after a database or model error.
INDEX_RETRY_SECONDS = 10
# The sweep queues a "waiting" document that has waited longer than this.
WAITING_TOO_LONG_SECONDS = 30
MOST_ERROR_CHARACTERS = 300

FIXED_INDEX_ERROR = "Search indexing failed. Ratios are not affected."
TOO_MUCH_TEXT_ERROR = "Too much text to index for search."

# What the job returns.
INDEXED = "indexed"
FAILED = "failed"
GONE = "gone"
SKIPPED = "skipped"


# The error for a model that gives vectors of another size, for example 384.
def wrong_size_error(size: int | None) -> str:
    return f"The embedding model gives {size} numbers; {EMBEDDING_DIMENSIONS} are needed. Ratios are not affected."


# How long a job waits after finding the turn busy: 15 to 20 seconds.
def busy_retry_seconds() -> float:
    spread = random.uniform(0, INDEX_BUSY_RETRY_SPREAD_SECONDS)
    return INDEX_BUSY_RETRY_SECONDS + spread


class IndexingTurn:
    """The worker's one indexing turn, shared by all its jobs (R11).

    Only the job that has the turn sends embedding requests. arq gives each job its
    own copy of ctx, so this one object is created at startup and shared.
    A job never waits for the turn: try_take answers at once.
    """

    def __init__(self) -> None:
        self.turn = asyncio.Semaphore(1)
        # When the turn was last released (time.monotonic), for the tests.
        self.released_at: float | None = None

    # Take the turn if it is free. Never waits: a busy turn gives False at once.
    # When the semaphore is free, acquire() returns without pausing, so no other job
    # can take the turn between the check and the acquire.
    async def try_take(self) -> bool:
        if self.turn.locked():
            return False
        await self.turn.acquire()
        return True

    def release(self) -> None:
        self.turn.release()
        self.released_at = time.monotonic()


class PagesNotLoaded(Exception):
    """The database failed while the pages were loaded. Not the document's fault."""


class TooMuchText(Exception):
    """The document gives more than MOST_CHUNKS chunks."""


@dataclass
class DocumentToIndex:
    case_id: UUID
    status: str
    search_status: str
    search_model: str | None
    search_tries: int


@dataclass
class IndexReport:
    """What the job's one log line says."""

    case_id: UUID | None = None
    chunks: int | None = None
    tries: int | None = None
    result: str = "retry"


@dataclass
class StepFourOutcome:
    """How step 4 ended: chunks with their vectors, a final result, or an error."""

    drafts: list[ChunkDraft] = field(default_factory=list)
    vectors: list[list[float]] = field(default_factory=list)
    final_result: str | None = None
    error: Exception | None = None


# ---------- Database steps (each runs in a thread) ----------


# Step 1: load the document's state, or None when it does not exist (any more).
def load_index_state(document_id: UUID) -> DocumentToIndex | None:
    with Session(engine) as session:
        document = session.get(DocumentRow, document_id)
        if document is None:
            return None
        return DocumentToIndex(
            case_id=document.case_id,
            status=document.status,
            search_status=document.search_status,
            search_model=document.search_model,
            search_tries=document.search_tries,
        )


# Step 3: mark the document "indexing". No try is counted yet.
def mark_indexing(session: Session, document_id: UUID) -> None:
    document = lock_document(session, document_id)
    document.search_status = "indexing"
    document.search_status_changed_at = func.now()


# Step 4 begins: count the try, once the job has the turn. Returns the new count.
def start_index_try(session: Session, document_id: UUID) -> int:
    document = lock_document(session, document_id)
    document.search_tries = document.search_tries + 1
    return document.search_tries


# Give a try back, when the database (not the document) stopped the work.
def give_back_index_try(session: Session, document_id: UUID) -> None:
    document = lock_document(session, document_id)
    if document.search_tries > 0:
        document.search_tries = document.search_tries - 1


# Mark indexing "failed". The model is stored too: the sweep reopens a failed
# document only when the model changes (R14).
def mark_index_failed(session: Session, document_id: UUID, error: str, model: str) -> None:
    document = lock_document(session, document_id)
    document.search_status = "failed"
    document.search_error = error[:MOST_ERROR_CHARACTERS]
    document.search_model = model
    document.search_status_changed_at = func.now()


# Step 4: the page numbers and texts of a document, in page order.
def load_page_texts(document_id: UUID) -> list[tuple[int, str]]:
    query = select(PageRow).where(PageRow.document_id == document_id).order_by(PageRow.page_number)
    pages = []
    with Session(engine) as session:
        for page in session.scalars(query):
            pages.append((page.page_number, page.text))
    return pages


# Step 5, one transaction: replace the chunks and mark the document "indexed".
# Old chunks are deleted first, so a job that runs twice never doubles them.
# Returns "indexed", or "skipped" when the document is no longer "ready".
def save_chunks(
    session: Session, document_id: UUID, drafts: list[ChunkDraft], vectors: list[list[float]], model: str
) -> str:
    document = lock_document(session, document_id)
    if document.status != "ready":
        # The file is being read again: its new pages get their own index job.
        session.rollback()
        return SKIPPED
    session.execute(delete(ChunkRow).where(ChunkRow.document_id == document_id))

    for number in range(len(drafts)):
        draft = drafts[number]
        chunk = ChunkRow(
            document_id=document_id,
            # Taken from the document row: the job gets only a document id.
            case_id=document.case_id,
            page_number=draft.page_number,
            chunk_index=draft.chunk_index,
            section=draft.section,
            text=draft.text,
            embedding=vectors[number],
            embedding_model=model,
        )
        session.add(chunk)
        # flush sends the rows; only the commit at the end really saves them.
        if (number + 1) % CHUNKS_PER_QUERY == 0:
            session.flush()

    document.search_status = "indexed"
    document.search_model = model
    document.chunk_count = len(drafts)
    document.indexed_at = func.now()
    document.search_error = None
    document.search_status_changed_at = func.now()
    return INDEXED


# ---------- Small helpers ----------


# The embedding provider: the one in ctx (tests), or the one the settings name.
def current_embedder(ctx: dict) -> Embedder:
    if "embedder" in ctx:
        return ctx["embedder"]
    return get_embedder()


# The trace id of the log lines: arq's job id (R5).
def trace_id_of(ctx: dict, document_id: UUID) -> str:
    if "job_id" in ctx:
        return ctx["job_id"]
    return index_job_id_for(document_id)


# Split a list of texts into batches of at most BATCH_SIZE.
def make_batches(texts: list[str]) -> list[list[str]]:
    batches = []
    for start in range(0, len(texts), BATCH_SIZE):
        batches.append(texts[start : start + BATCH_SIZE])
    return batches


# Set "failed" and return the result. Returns "gone" if the document was deleted.
# A database error raises Retry: the job runs again later and fails the document then.
async def fail_index(document_id: UUID, error: str, model: str) -> str:
    try:
        await asyncio.to_thread(run_write, mark_index_failed, document_id, error, model)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as database_error:
        logger.warning(
            "Database error marking indexing of document %s failed: %s", document_id, type(database_error).__name__
        )
        raise Retry(defer=INDEX_RETRY_SECONDS) from database_error
    return FAILED


# Give the try back and run the job again later.
# Returns "gone" if the document was deleted; otherwise always raises Retry.
async def give_back_and_retry(document_id: UUID) -> str:
    try:
        await asyncio.to_thread(run_write, give_back_index_try, document_id)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        # The give-back itself failed, so this try stays counted. Accepted: the
        # database failed twice in a row, and the job still runs again later.
        logger.warning(
            "Database error giving an index try back for document %s: %s", document_id, type(error).__name__
        )
        raise Retry(defer=INDEX_RETRY_SECONDS) from error
    raise Retry(defer=INDEX_RETRY_SECONDS)


# ---------- Waiting for embedding threads ----------


# Wait until every embedding thread of this job has ended (R10 step 4).
# A thread cannot be stopped. Cancelling its asyncio task returns at once while the
# thread keeps running, so this waits on the inner futures themselves, through a
# shield. A cancel that comes meanwhile is kept and raised again at the end.
async def wait_for_threads(inner_futures: list[asyncio.Future]) -> None:
    if len(inner_futures) == 0:
        return
    all_done = asyncio.gather(*inner_futures, return_exceptions=True)
    kept_cancel = None
    while not all_done.done():
        try:
            await asyncio.shield(all_done)
        except asyncio.CancelledError as cancel:
            kept_cancel = cancel
    if kept_cancel is not None:
        raise kept_cancel


# Embed the texts in batches of 16, at most 2 requests at a time.
# Every request runs in a thread; the job awaits it only through a shield, so a
# timeout or a cancel never loses track of a thread that still runs.
async def embed_batches(
    texts: list[str], embedder: Embedder, case_id: UUID, trace_id: str, inner_futures: list[asyncio.Future]
) -> list[list[float]]:
    batches = make_batches(texts)
    vectors = []
    for start in range(0, len(batches), EMBEDDING_REQUESTS_AT_ONCE):
        group = batches[start : start + EMBEDDING_REQUESTS_AT_ONCE]
        group_futures = []
        for batch in group:
            request = asyncio.to_thread(
                embed_texts, batch, "document", str(case_id), trace_id, BATCH_DEADLINE_SECONDS, embedder
            )
            inner = asyncio.ensure_future(request)
            inner_futures.append(inner)
            group_futures.append(inner)
        for inner in group_futures:
            result = await asyncio.shield(inner)
            for vector in result.vectors:
                vectors.append(vector)
    return vectors


# Embed every text. Whatever ends this (success, a timeout, an error or a cancel),
# it returns or raises only once all its threads have ended.
async def embed_all(texts: list[str], embedder: Embedder, case_id: UUID, trace_id: str) -> list[list[float]]:
    inner_futures = []
    try:
        return await embed_batches(texts, embedder, case_id, trace_id, inner_futures)
    finally:
        await wait_for_threads(inner_futures)


# ---------- The job's steps ----------


# Steps 1 to 3. Returns None to go on, or a final result.
async def prepare_index(document_id: UUID, model: str, report: IndexReport) -> str | None:
    try:
        document = await asyncio.to_thread(load_index_state, document_id)
        if document is None:
            return GONE
        report.case_id = document.case_id
        report.tries = document.search_tries
        if document.status != "ready":
            return SKIPPED
        # A failed document is reopened only by the sweep, after a model change (R14).
        if document.search_status == "failed":
            return SKIPPED
        if document.search_status == "indexed" and document.search_model == model:
            return SKIPPED
        if document.search_tries >= MOST_SEARCH_TRIES:
            return await fail_index(document_id, FIXED_INDEX_ERROR, model)
        await asyncio.to_thread(run_write, mark_indexing, document_id)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        # The database is down or busy: try the whole job again a little later.
        logger.warning("Database error before indexing document %s: %s", document_id, type(error).__name__)
        raise Retry(defer=INDEX_RETRY_SECONDS) from error
    return None


# Count this try, once the job has the turn. Returns None, or "gone".
# A database error raises Retry: no try was counted, so none is given back.
async def count_index_try(document_id: UUID, report: IndexReport) -> str | None:
    try:
        report.tries = await asyncio.to_thread(run_write, start_index_try, document_id)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        logger.warning("Database error before indexing document %s: %s", document_id, type(error).__name__)
        raise Retry(defer=INDEX_RETRY_SECONDS) from error
    return None


# Load the pages, cut them into chunks and embed them, all inside the job's timeout.
async def chunk_and_embed(
    ctx: dict, document_id: UUID, embedder: Embedder, report: IndexReport
) -> tuple[list[ChunkDraft], list[list[float]]]:
    settings = job_settings(ctx)
    async with asyncio.timeout(settings.index_timeout_seconds):
        try:
            pages = await asyncio.to_thread(load_page_texts, document_id)
        except SQLAlchemyError as error:
            raise PagesNotLoaded() from error
        drafts = make_chunks(pages)
        report.chunks = len(drafts)
        if len(drafts) > MOST_CHUNKS:
            raise TooMuchText()
        texts = []
        for draft in drafts:
            texts.append(embedding_input(draft))
        vectors = await embed_all(texts, embedder, report.case_id, trace_id_of(ctx, document_id))
    return drafts, vectors


# Step 4, in the job's turn: count the try, then chunk and embed.
# Errors come back in the outcome, so they are handled after the turn is released.
# CancelledError is not an Exception, so a stopped worker still reaches arq.
async def count_try_and_embed(
    ctx: dict, document_id: UUID, embedder: Embedder, report: IndexReport
) -> StepFourOutcome:
    final_result = await count_index_try(document_id, report)
    if final_result is not None:
        return StepFourOutcome(final_result=final_result)
    try:
        drafts, vectors = await chunk_and_embed(ctx, document_id, embedder, report)
    except Exception as error:
        return StepFourOutcome(error=error)
    return StepFourOutcome(drafts=drafts, vectors=vectors)


# Decide what happens after step 4 failed (R12).
# Raises Retry for another try, or returns "failed" (or "gone").
async def after_failed_embedding(document_id: UUID, tries: int, error: Exception, model: str) -> str:
    if isinstance(error, PagesNotLoaded):
        # The database failed, not the document: the try is given back.
        logger.warning("Database error loading the pages of document %s.", document_id)
        return await give_back_and_retry(document_id)
    if isinstance(error, TooMuchText):
        return await fail_index(document_id, TOO_MUCH_TEXT_ERROR, model)

    # Only the id, the try and the kind of error: never its message or any text.
    logger.warning("Indexing document %s failed on try %s: %s", document_id, tries, type(error).__name__)
    if isinstance(error, ModelOutputError) and error.problem == WRONG_SIZE:
        # The same model always gives the same size: trying again would not help.
        return await fail_index(document_id, wrong_size_error(error.size), model)
    # A timeout, a model that is down, unusable vectors or anything unexpected.
    if tries < MOST_SEARCH_TRIES:
        raise Retry(defer=INDEX_RETRY_SECONDS)
    return await fail_index(document_id, FIXED_INDEX_ERROR, model)


# Step 5: save the chunks. Returns "indexed", "skipped", "failed" or "gone".
async def save_index(document_id: UUID, outcome: StepFourOutcome, model: str, tries: int) -> str:
    try:
        return await asyncio.to_thread(run_write, save_chunks, document_id, outcome.drafts, outcome.vectors, model)
    except DocumentGone:
        return GONE
    except DataError as error:
        # The database refused the data itself (for example a value too big for it).
        # The same save would fail the same way every time, so the try stays
        # counted: retried like a failed embedding, then "failed" on try 3 (R12).
        return await after_failed_embedding(document_id, tries, error, model)
    except SQLAlchemyError as error:
        if isinstance(getattr(error, "orig", None), QueryCanceled):
            # The save took too long and the database stopped it. It would probably take
            # as long again, so this try stays counted: never an endless loop.
            return await after_failed_embedding(document_id, tries, error, model)
        # The vectors were made; only the database failed. The try is given back.
        logger.warning("Database error saving the chunks of document %s: %s", document_id, type(error).__name__)
        return await give_back_and_retry(document_id)


# Steps 1 to 5.
async def index_steps(ctx: dict, document_id: UUID, report: IndexReport) -> str:
    embedder = current_embedder(ctx)
    model = embedder.model
    final_result = await prepare_index(document_id, model, report)
    if final_result is not None:
        return final_result

    # Step 4 needs the worker's indexing turn. A busy turn: leave the arq slot at once
    # and come back in 15 to 20 s, with no try counted (R11).
    turn = ctx.get("indexing")
    if turn is not None:
        has_turn = await turn.try_take()
        if not has_turn:
            report.result = "busy"
            raise Retry(defer=busy_retry_seconds())
    try:
        outcome = await count_try_and_embed(ctx, document_id, embedder, report)
    finally:
        # Reached only once every embedding thread of this job has ended (embed_all).
        if turn is not None:
            turn.release()

    if outcome.final_result is not None:
        return outcome.final_result
    if outcome.error is not None:
        return await after_failed_embedding(document_id, report.tries, outcome.error, model)
    return await save_index(document_id, outcome, model, report.tries)


# The job: index one ready document for search.
# Returns "indexed", "failed", "gone" or "skipped". Raises Retry to be run again later.
async def index_document(ctx: dict, document_id: str) -> str:
    started = time.monotonic()
    report = IndexReport()
    try:
        document_uuid = UUID(document_id)
        report.result = await index_steps(ctx, document_uuid, report)
        return report.result
    finally:
        # One line per run. Only ids and counts, never text from the file.
        seconds = time.monotonic() - started
        logger.info(
            "index document=%s case=%s chunks=%s seconds=%.2f try=%s result=%s",
            document_id, report.case_id, report.chunks, seconds, report.tries, report.result,
        )


# ---------- The index sweep (R14) ----------


# Documents whose vectors came from another model: start them again at "waiting".
# This covers "indexed" with another model and "failed" with another model (or none).
# Returns their ids. One transaction.
def reset_for_new_model(session: Session, model: str) -> list[UUID]:
    other_model = DocumentRow.search_model.is_distinct_from(model)
    indexed_or_failed = or_(DocumentRow.search_status == "indexed", DocumentRow.search_status == "failed")
    statement = (
        update(DocumentRow)
        .where(DocumentRow.status == "ready", indexed_or_failed, other_model)
        .values(
            search_status="waiting",
            search_tries=0,
            search_error=None,
            search_status_changed_at=func.now(),
        )
        .returning(DocumentRow.id)
        .execution_options(synchronize_session=False)
    )
    reset_ids = list(session.scalars(statement))
    session.commit()
    return reset_ids


# Documents whose index job was probably lost.
def find_waiting_documents(session: Session, settings: JobSettings) -> list[UUID]:
    waiting_cutoff = func.now() - timedelta(seconds=WAITING_TOO_LONG_SECONDS)
    # Twice arq's lock: by then a job that still ran would have ended long ago.
    stuck_seconds = 2 * worker_lock_seconds(settings)
    indexing_cutoff = func.now() - timedelta(seconds=stuck_seconds)

    waiting_too_long = and_(
        DocumentRow.search_status == "waiting", DocumentRow.search_status_changed_at < waiting_cutoff
    )
    stuck = and_(DocumentRow.search_status == "indexing", DocumentRow.search_status_changed_at < indexing_cutoff)
    query = (
        select(DocumentRow.id)
        .where(DocumentRow.status == "ready", or_(waiting_too_long, stuck))
        .order_by(DocumentRow.uploaded_at)
    )
    return list(session.scalars(query))


# The ids of every document the sweep should queue: reset ones first.
def find_documents_to_index(settings: JobSettings, model: str) -> list[UUID]:
    with Session(engine) as session:
        document_ids = reset_for_new_model(session, model)
        for document_id in find_waiting_documents(session, settings):
            if document_id not in document_ids:
                document_ids.append(document_id)
    return document_ids


# Queue the index job of every document that needs one. Works only by document id.
# Returns how many jobs were newly queued (a job that is still queued is not doubled).
async def sweep_search_index(ctx: dict) -> int:
    settings = job_settings(ctx)
    model = current_embedder(ctx).model
    document_ids = await asyncio.to_thread(find_documents_to_index, settings, model)
    queued = 0
    for document_id in document_ids:
        job = await ctx["redis"].enqueue_job(INDEX_DOCUMENT, str(document_id), _job_id=index_job_id_for(document_id))
        if job is not None:
            queued = queued + 1
    logger.info("Index sweep found %s document(s) to index and queued %s.", len(document_ids), queued)
    return queued
