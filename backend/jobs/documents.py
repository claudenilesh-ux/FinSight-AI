# The background job that reads an uploaded PDF, and the sweep that re-queues
# documents whose job was lost (spec 04, R4, R7, R9).
#
# The worker (worker.py) runs these functions. ctx is arq's job context, a dict:
#   "settings"        JobSettings (jobs/settings.py)
#   "shared_pool"     the page-reading process pool (SharedPool below), if there is one
#   "reader"          optional: tests put a different page reader here,
#                     called as reader(content, pool)
#   "redis"           the queue connection (arq adds it)
#   "job_try"         arq's count of runs of this job (arq adds it)
#
# Once the pages are saved, the job hands the document to the search index job
# (jobs/indexing.py, spec 05 R13). Ratios never wait for that job.
#
# The database steps use the normal sync session in asyncio.to_thread,
# so they never block the event loop that runs the other jobs.

import asyncio
import logging
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import redis
from arq import Retry
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, undefer
from sqlalchemy.orm.exc import StaleDataError

from database.connection import engine
from database.tables import ChunkRow, DocumentRow, PageRow
from jobs.queue import (
    ENQUEUE_DEADLINE_SECONDS,
    INDEX_DOCUMENT,
    PROCESS_DOCUMENT,
    index_job_id_for,
    job_id_for,
)
from jobs.settings import JobSettings, read_job_settings
from jobs.time_limits import most_turn_wait_seconds, worker_lock_seconds
from pdf import ocr
from pdf.parallel import PoolNotReady, new_pool, read_pages, stop_pool
from pdf.reader import PageRead

logger = logging.getLogger("jobs")

MOST_TRIES = 3
FIXED_ERROR = "Processing failed. Delete the file and upload it again."
MOST_ERROR_CHARACTERS = 300
# Wait this long before trying again after a database error, or after a failed read.
DATABASE_RETRY_SECONDS = 10
READ_RETRY_SECONDS = 2
# The sweep re-queues a "queued" document that has waited longer than this.
QUEUED_TOO_LONG_SECONDS = 30
# The time limits (JOBS_AT_ONCE, arq_job_timeout, worker_lock_seconds and others)
# live in jobs/time_limits.py.

# What the job returns.
READY = "ready"
FAILED = "failed"
GONE = "gone"
SKIPPED = "skipped"


class DocumentGone(Exception):
    """The document was deleted while the job ran."""


@dataclass
class DocumentToRead:
    case_id: UUID
    status: str
    tries: int
    content: bytes


@dataclass
class JobReport:
    """What the job's one log line says."""

    case_id: UUID | None = None
    pages: int | None = None
    tries: int | None = None


# ---------- Database steps (each runs in a thread) ----------


# Step 1: load the document, or None when it does not exist (any more).
def load_document(document_id: UUID) -> DocumentToRead | None:
    with Session(engine) as session:
        # content is deferred on the table; undefer loads it in the same query.
        query = select(DocumentRow).where(DocumentRow.id == document_id).options(undefer(DocumentRow.content))
        document = session.scalars(query).first()
        if document is None:
            return None
        return DocumentToRead(document.case_id, document.status, document.tries, document.content)


# Lock one document row until the commit, or raise DocumentGone.
# A delete that comes later waits for us; one that came first makes the row disappear.
def lock_document(session: Session, document_id: UUID) -> DocumentRow:
    document = session.get(DocumentRow, document_id, with_for_update=True)
    if document is None:
        raise DocumentGone()
    return document


# Run a database step. A foreign-key or stale-row error means the document was
# deleted at the same time: the transaction is rolled back and DocumentGone raised.
def run_write(step, document_id: UUID, *values):
    with Session(engine) as session:
        try:
            result = step(session, document_id, *values)
            session.commit()
        except (IntegrityError, StaleDataError) as error:
            session.rollback()
            raise DocumentGone() from error
    return result


# Step 3: mark the document "processing". The try is not counted yet: the job may
# still wait for its reading turn, and a stop while it waits must not use a try (R-17).
def mark_processing(session: Session, document_id: UUID) -> None:
    document = lock_document(session, document_id)
    document.status = "processing"
    document.status_changed_at = func.now()


# Step 4 begins: count the try, once the job has its reading turn. Returns the new tries.
def start_try(session: Session, document_id: UUID) -> int:
    document = lock_document(session, document_id)
    document.tries = document.tries + 1
    return document.tries


# Give a try back, when someone else's failure stopped our read.
def give_back_try(session: Session, document_id: UUID) -> None:
    document = lock_document(session, document_id)
    if document.tries > 0:
        document.tries = document.tries - 1


# Mark the document "failed" with a short reason.
def mark_failed(session: Session, document_id: UUID, error: str) -> None:
    document = lock_document(session, document_id)
    document.status = "failed"
    document.error = error[:MOST_ERROR_CHARACTERS]
    document.status_changed_at = func.now()


# Step 5, one transaction: replace the pages and mark the document "ready".
# Old pages are deleted first, so a job that runs twice never doubles them.
# The old search chunks go too, and the search index starts again at "waiting"
# (spec 05, R13): new pages need new chunks.
# Hidden text was already removed from each page's text (spec 10b, R2); the pages
# it was removed from are listed, so the analyst reviews them (R4).
def save_pages(session: Session, document_id: UUID, pages: list[PageRead]) -> None:
    document = lock_document(session, document_id)
    session.execute(delete(PageRow).where(PageRow.document_id == document_id))
    session.execute(delete(ChunkRow).where(ChunkRow.document_id == document_id))

    pages_without_text = []
    for page_number, page in enumerate(pages, start=1):
        session.add(PageRow(document_id=document_id, page_number=page_number, text=page.text))
        # A page without text is probably a scanned picture.
        if page.text == "":
            pages_without_text.append(page_number)

    document.status = "ready"
    document.page_count = len(pages)
    document.pages_without_text = pages_without_text
    document.pages_with_hidden_text = pages_with_hidden_text(pages)
    document.pages_read_by_ocr = pages_read_by_ocr(pages)
    document.pages_without_ocr = pages_without_ocr(pages)
    document.processed_at = func.now()
    document.status_changed_at = func.now()
    document.error = None
    reset_search_index(document)


# The kinds of hidden text found on all pages, sorted and without repeats.
def hidden_kinds_of(pages: list[PageRead]) -> list[str]:
    kinds = []
    for page in pages:
        for kind in page.hidden_kinds:
            if kind not in kinds:
                kinds.append(kind)
    kinds.sort()
    return kinds


# The page numbers (from 1) that had hidden text removed.
def pages_with_hidden_text(pages: list[PageRead]) -> list[int]:
    numbers = []
    for page_number, page in enumerate(pages, start=1):
        if page.hidden_kinds:
            numbers.append(page_number)
    return numbers


# One WARNING line for a document with hidden text (spec 10b, R5).
# Only ids, page numbers and kinds: never page text. No line for a normal document.
def log_hidden_text(document_id: UUID, case_id: UUID | None, pages: list[PageRead]) -> None:
    numbers = pages_with_hidden_text(pages)
    if not numbers:
        return
    logger.warning(
        "document hidden text: document_id=%s case_id=%s pages=%s kinds=%s",
        document_id, case_id, numbers, hidden_kinds_of(pages),
    )


# ---------- Scanned pages (spec 03a) ----------

# The page numbers (from 1) that were read by OCR (R9).
def pages_read_by_ocr(pages: list[PageRead]) -> list[int]:
    numbers = []
    for page_number, page in enumerate(pages, start=1):
        if page.ocr == ocr.READ:
            numbers.append(page_number)
    return numbers


# The page numbers (from 1) that look scanned but were not read: skipped, unavailable
# or too large (R9).
def pages_without_ocr(pages: list[PageRead]) -> list[int]:
    numbers = []
    for page_number, page in enumerate(pages, start=1):
        if page.ocr != ocr.NO and page.ocr != ocr.READ:
            numbers.append(page_number)
    return numbers


# One log line per scanned page (R8), written here in the job, not in a pool process.
# Only ids, page numbers, counts and error names: never the page's text.
def log_ocr_page(document_id: UUID, page_number: int, page: PageRead) -> None:
    if page.ocr == ocr.READ:
        logger.info(
            "ocr page: document_id=%s page=%d characters=%d seconds=%.1f",
            document_id, page_number, len(page.text), page.ocr_seconds,
        )
        return
    if page.ocr == ocr.UNAVAILABLE:
        # No error name means OCR was off or not installed: the setting.
        error = page.ocr_error
        if error == "":
            error = "setting"
        logger.warning(
            "ocr page: document_id=%s page=%d result=unavailable error=%s",
            document_id, page_number, error,
        )
        return
    # "skipped" or "too_large"
    logger.info("ocr page: document_id=%s page=%d result=%s", document_id, page_number, page.ocr)


# The OCR log lines of one document: none for a page that is not a scan.
def log_ocr_pages(document_id: UUID, pages: list[PageRead]) -> None:
    for page_number, page in enumerate(pages, start=1):
        if page.ocr != ocr.NO:
            log_ocr_page(document_id, page_number, page)


# Mark the document's search index as "not done yet", for the index job (spec 05, R13).
def reset_search_index(document: DocumentRow) -> None:
    document.search_status = "waiting"
    document.search_tries = 0
    document.search_error = None
    document.search_model = None
    document.chunk_count = None
    document.indexed_at = None
    document.search_status_changed_at = func.now()


# ---------- The process pool ----------


class SharedPool:
    """The worker's page-reading pool, shared by all jobs.

    arq gives each job its own copy of ctx, so a value written into ctx by one job
    is not seen by the others. This one object is shared, so a replaced pool and its
    new generation are seen by every job.
    """

    def __init__(self, pool: ProcessPoolExecutor | None) -> None:
        # None means "no usable pool": the old one was stopped and no new one
        # started yet. The next job that asks for the pool starts one.
        self.pool: ProcessPoolExecutor | None = pool
        # Goes up by 1 each time the pool is replaced.
        self.generation = 0
        # Only one job replaces the pool at a time; readers wait meanwhile.
        self.lock = asyncio.Lock()
        # Only one job reads in the pool at a time: each read already uses every
        # process. A job waits for its turn before its own timeout starts, so the
        # timeout measures only its own reading, never the time spent in the queue.
        self.reading_turn = asyncio.Semaphore(1)


# Stop a pool that was started for a job that was stopped before it could use it.
# Runs when the start finishes, so its processes are never left running.
def stop_unused_pool(starting: asyncio.Future) -> None:
    if starting.cancelled():
        return
    if starting.exception() is not None:
        return
    stop_pool(starting.result())


# Start a new pool and store it in shared.pool. The caller holds shared.lock.
#
# Starting new processes takes about a second, so it runs in a thread. The start is
# shielded: if this job is stopped meanwhile (arq's own timeout, or SIGTERM), the
# thread goes on, and the pool it starts is stopped as soon as it is ready. shared.pool
# then stays None, so the next job starts a fresh pool. A stopped pool is never kept.
# Raises PoolNotReady when the pool does not start in time (pdf/parallel.py).
async def start_new_pool(shared: SharedPool) -> None:
    starting = asyncio.ensure_future(asyncio.to_thread(new_pool))
    try:
        shared.pool = await asyncio.shield(starting)
    except asyncio.CancelledError:
        starting.add_done_callback(stop_unused_pool)
        raise


# The pool and its generation, read together. Waits while another job replaces the pool,
# and starts a new pool when the last start failed or was stopped.
# Raises PoolNotReady when that start fails too.
async def current_pool(ctx: dict) -> tuple[ProcessPoolExecutor | None, int | None]:
    shared = ctx.get("shared_pool")
    if shared is None:
        return None, None
    async with shared.lock:
        if shared.pool is None:
            await start_new_pool(shared)
        return shared.pool, shared.generation


# Replace a pool after a timeout or a break, unless another job has already done it,
# so 4 jobs that fail together rebuild it once. Returns True if this job replaced it.
async def replace_pool(ctx: dict, generation_seen: int | None) -> bool:
    shared = ctx.get("shared_pool")
    if shared is None:
        return False
    async with shared.lock:
        if shared.generation != generation_seen:
            return False
        # Raise the generation first: a job whose read fails on the stopped pool
        # while the new one starts must already see that the pool was replaced.
        # Jobs asking for the pool still wait for the new one, because of the lock.
        shared.generation = generation_seen + 1
        old_pool = shared.pool
        # Marked "no usable pool" before it is stopped: if the start below fails or
        # this job is stopped, the next job starts a new pool instead of using the old one.
        shared.pool = None
        if old_pool is not None:
            stop_pool(old_pool)
        try:
            await start_new_pool(shared)
        except PoolNotReady as error:
            logger.warning("A new page-reading pool did not start: %s The next job tries again.", error)
            return True
    logger.warning("Replaced the page-reading pool (generation %s).", shared.generation)
    return True


# True for the error a pool gives when it was already stopped:
# "cannot schedule new futures after shutdown".
def is_stopped_pool_error(error: Exception) -> bool:
    if not isinstance(error, RuntimeError):
        return False
    return "after shutdown" in str(error)


# True when another job replaced the pool since this job read the generation.
def pool_was_replaced(ctx: dict, generation_seen: int | None) -> bool:
    shared = ctx.get("shared_pool")
    if shared is None:
        return False
    return shared.generation != generation_seen


# ---------- The job ----------


def job_settings(ctx: dict) -> JobSettings:
    if "settings" in ctx:
        return ctx["settings"]
    return read_job_settings()


# Step 4: wait the eval delay (if any) and read the pages, all inside the timeout.
async def read_with_timeout(ctx: dict, content: bytes, pool) -> list[PageRead]:
    settings = job_settings(ctx)
    async with asyncio.timeout(settings.job_timeout_seconds):
        if settings.processing_delay_seconds > 0:
            await asyncio.sleep(settings.processing_delay_seconds)
        # Tests may put their own reader in ctx; it is called as reader(content, pool).
        if "reader" not in ctx:
            return await read_pages(content, pool, ocr_on=settings.ocr_on)
        reader = ctx["reader"]
        return await reader(content, pool)


# Set "failed" and return the result. Returns "gone" if the document was deleted.
# A database error raises Retry: the job runs again later and fails the file then.
# (It must not escape the job: arq would give up and the row would stay "processing".)
async def fail(document_id: UUID, error: str) -> str:
    try:
        await asyncio.to_thread(run_write, mark_failed, document_id, error)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as database_error:
        logger.warning("Database error marking document %s failed: %s", document_id, type(database_error).__name__)
        raise Retry(defer=DATABASE_RETRY_SECONDS) from database_error
    return FAILED


# Decide what happens after a read that did not finish (R7).
# Raises Retry for another try, or returns "failed" (or "gone") on the last try.
async def after_failed_read(ctx, document_id: UUID, tries: int, generation_seen, error) -> str:
    # Another job replaced the pool while this job used it. Whatever the error
    # (a broken pool, or "cannot schedule new futures after shutdown" from a pool
    # that was already stopped), it is not this file's fault, so the try is given back.
    # A timeout still counts: it is this job's own clock, and a slow file must not
    # get its tries back for ever.
    if not isinstance(error, TimeoutError):
        if pool_was_replaced(ctx, generation_seen):
            return await retry_without_counting(document_id)

    # The shared pool was stopped but not replaced. That should not happen, but a
    # stopped pool must never stay for ever: replace it now. Not this file's fault.
    if is_stopped_pool_error(error):
        await replace_pool(ctx, generation_seen)
        return await retry_without_counting(document_id)

    if isinstance(error, (TimeoutError, BrokenProcessPool)):
        replaced_here = await replace_pool(ctx, generation_seen)
        # A broken pool that another job replaced just before us: also not our fault.
        if isinstance(error, BrokenProcessPool) and not replaced_here:
            if pool_was_replaced(ctx, generation_seen):
                return await retry_without_counting(document_id)
    else:
        # Something unexpected: the kind of error goes in the log, never page text.
        logger.warning("Reading document %s failed: %s", document_id, type(error).__name__)

    if tries < MOST_TRIES:
        raise Retry(defer=READ_RETRY_SECONDS)
    return await fail(document_id, FIXED_ERROR)


# Give the try back and run the job again later (after defer_seconds).
# Returns "gone" if the document was deleted; otherwise always raises Retry.
async def retry_without_counting(document_id: UUID, defer_seconds: int = READ_RETRY_SECONDS) -> str:
    try:
        await asyncio.to_thread(run_write, give_back_try, document_id)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        # The give-back itself failed, so this try stays counted. That is accepted:
        # it only happens when the database fails twice in a row, and the job still
        # runs again later instead of stopping with the row left "processing".
        logger.warning("Database error giving a try back for document %s: %s", document_id, type(error).__name__)
        raise Retry(defer=DATABASE_RETRY_SECONDS) from error
    raise Retry(defer=defer_seconds)


# Steps 1 to 3. Returns the document, or a final result.
async def prepare(document_id: UUID, report: JobReport) -> tuple[DocumentToRead | None, str | None]:
    try:
        document = await asyncio.to_thread(load_document, document_id)
        if document is None:
            return None, GONE
        report.case_id = document.case_id
        report.tries = document.tries
        if document.status == "ready" or document.status == "failed":
            return None, SKIPPED
        if document.tries >= MOST_TRIES:
            return None, await fail(document_id, FIXED_ERROR)
        await asyncio.to_thread(run_write, mark_processing, document_id)
    except DocumentGone:
        return None, GONE
    except SQLAlchemyError as error:
        # The database is down or busy: try the whole job again a little later.
        logger.warning("Database error before reading document %s: %s", document_id, type(error).__name__)
        raise Retry(defer=DATABASE_RETRY_SECONDS) from error
    return document, None


# Count this try, right before the read. Returns None, or "gone" when the document
# was deleted. A database error raises Retry: no try was counted, so none is given back.
async def count_try(document_id: UUID, report: JobReport) -> str | None:
    try:
        report.tries = await asyncio.to_thread(run_write, start_try, document_id)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        logger.warning("Database error before reading document %s: %s", document_id, type(error).__name__)
        raise Retry(defer=DATABASE_RETRY_SECONDS) from error
    return None


# Wait for this job's turn to read in the shared pool.
# Returns False when the turn did not come in time.
async def wait_for_reading_turn(ctx: dict, shared: SharedPool) -> bool:
    settings = job_settings(ctx)
    try:
        async with asyncio.timeout(most_turn_wait_seconds(settings.job_timeout_seconds)):
            await shared.reading_turn.acquire()
    except TimeoutError:
        return False
    return True


# Step 4 with the failure rules of R7.
# Returns the pages read, or a final result ("failed" or "gone"). Raises Retry to run again.
async def read_document(
    ctx: dict, document_id: UUID, document: DocumentToRead, report: JobReport
) -> tuple[list[PageRead] | None, str | None]:
    try:
        pool, generation_seen = await current_pool(ctx)
    except PoolNotReady as error:
        # No pool could be started. Not this file's fault: give the try back.
        logger.warning("No page-reading pool for document %s: %s", document_id, error)
        return None, await retry_without_counting(document_id)
    try:
        pages = await read_with_timeout(ctx, document.content, pool)
    except ValueError as error:
        # The file itself cannot be read. Trying again would not help.
        return None, await fail(document_id, str(error))
    except Exception as error:
        # Timeouts, a broken pool and anything unexpected. CancelledError is not an
        # Exception, so a stopped worker still lets arq run the job again.
        return None, await after_failed_read(ctx, document_id, report.tries, generation_seen, error)
    return pages, None


# Step 4 in this job's turn. The try is counted only once the turn has come, so a job
# that is stopped or gives up while it waits never uses a try (R-17). The turn also
# covers a pool replacement after a failed read, so the next job never sends its pages
# to a pool that is about to be stopped.
async def read_in_turn(
    ctx: dict, document_id: UUID, document: DocumentToRead, report: JobReport
) -> tuple[list[PageRead] | None, str | None]:
    shared = ctx.get("shared_pool")
    if shared is None:
        # No shared pool (tests that read in a thread): nothing to take turns on.
        return await count_try_and_read(ctx, document_id, document, report)

    has_turn = await wait_for_reading_turn(ctx, shared)
    if not has_turn:
        # Other files kept the pool busy. No try was counted: just run again later.
        raise Retry(defer=READ_RETRY_SECONDS)
    try:
        return await count_try_and_read(ctx, document_id, document, report)
    finally:
        shared.reading_turn.release()


# Count the try, then read (step 4).
async def count_try_and_read(
    ctx: dict, document_id: UUID, document: DocumentToRead, report: JobReport
) -> tuple[list[PageRead] | None, str | None]:
    final_result = await count_try(document_id, report)
    if final_result is not None:
        return None, final_result
    return await read_document(ctx, document_id, document, report)


# Steps 4 and 5. The save (step 5) runs after the turn, so other jobs can read meanwhile.
async def read_and_save(ctx: dict, document_id: UUID, document: DocumentToRead, report: JobReport) -> str:
    pages, final_result = await read_in_turn(ctx, document_id, document, report)
    if final_result is not None:
        return final_result

    report.pages = len(pages)
    try:
        await asyncio.to_thread(run_write, save_pages, document_id, pages)
    except DocumentGone:
        return GONE
    except SQLAlchemyError as error:
        # The file was read correctly; only the database failed. Not this file's
        # fault, so the try is given back and the job runs again later (R-11).
        logger.warning("Database error saving document %s: %s", document_id, type(error).__name__)
        return await retry_without_counting(document_id, DATABASE_RETRY_SECONDS)
    log_hidden_text(document_id, report.case_id, pages)
    log_ocr_pages(document_id, pages)
    return READY


# Put the search index job on the queue (spec 05, R13). Only the real worker has a
# queue connection in ctx["redis"]; tests that run the job inline have none.
# A hanging Redis must not hold the reading job, so the call gets at most 1.5 s.
# When it fails, the document stays "ready" and the index sweep queues the job later.
async def hand_off_to_indexing(ctx: dict, document_id: UUID) -> None:
    if "redis" not in ctx:
        return
    putting_job = ctx["redis"].enqueue_job(
        INDEX_DOCUMENT, str(document_id), _job_id=index_job_id_for(document_id)
    )
    try:
        await asyncio.wait_for(putting_job, ENQUEUE_DEADLINE_SECONDS)
    except (OSError, redis.RedisError, TimeoutError) as error:
        # Only the id and the kind of error, never text from the file.
        logger.warning(
            "Could not queue the index job for document %s: %s. The index sweep will pick it up.",
            document_id,
            type(error).__name__,
        )


# The job: read one uploaded PDF and save its pages.
# Returns "ready", "failed", "gone" or "skipped". Raises Retry to be run again later.
async def process_document(ctx: dict, document_id: str) -> str:
    started = time.monotonic()
    report = JobReport()
    result = "retry"
    try:
        document_uuid = UUID(document_id)
        document, final_result = await prepare(document_uuid, report)
        if final_result is not None:
            result = final_result
        else:
            result = await read_and_save(ctx, document_uuid, document, report)
        if result == READY:
            await hand_off_to_indexing(ctx, document_uuid)
        return result
    finally:
        # One line per run. Only ids and counts, never text from the file.
        seconds = time.monotonic() - started
        logger.info(
            "document=%s case=%s pages=%s seconds=%.2f try=%s result=%s",
            document_id, report.case_id, report.pages, seconds, report.tries, result,
        )


# ---------- The sweep ----------


# The ids of documents whose job was probably lost.
def find_lost_documents(settings: JobSettings) -> list[UUID]:
    queued_cutoff = func.now() - timedelta(seconds=QUEUED_TOO_LONG_SECONDS)
    # Twice arq's lock on a running job (one value for every job of the worker,
    # jobs/time_limits.py): by then a job that still ran would have ended long ago.
    # 1,520 s at the defaults (spec 05, R15).
    stuck_seconds = 2 * worker_lock_seconds(settings)
    processing_cutoff = func.now() - timedelta(seconds=stuck_seconds)

    waiting_too_long = and_(DocumentRow.status == "queued", DocumentRow.uploaded_at < queued_cutoff)
    stuck = and_(DocumentRow.status == "processing", DocumentRow.status_changed_at < processing_cutoff)
    query = select(DocumentRow.id).where(or_(waiting_too_long, stuck)).order_by(DocumentRow.uploaded_at)
    with Session(engine) as session:
        return list(session.scalars(query))


# Re-queue every document whose job was lost: an upload made while Redis was down,
# Redis losing its data, or a job arq gave up on. Works only by document id.
# Returns how many jobs were newly queued (a job that is still queued is not doubled).
async def sweep_documents(ctx: dict) -> int:
    settings = job_settings(ctx)
    document_ids = await asyncio.to_thread(find_lost_documents, settings)
    queued = 0
    for document_id in document_ids:
        job = await ctx["redis"].enqueue_job(PROCESS_DOCUMENT, str(document_id), _job_id=job_id_for(document_id))
        if job is not None:
            queued = queued + 1
    logger.info("Sweep found %s waiting document(s) and queued %s.", len(document_ids), queued)
    return queued
