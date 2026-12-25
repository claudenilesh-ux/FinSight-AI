# The background worker. Start it from the backend folder with:
#
#     arq worker.WorkerSettings
#
# It takes "read this PDF" jobs from Redis (put there by the API, jobs/queue.py),
# reads the pages in a pool of processes (pdf/parallel.py) and saves them
# (jobs/documents.py). Then it indexes each ready document for search
# (jobs/indexing.py, spec 05). It also runs the memo agent (jobs/agent.py, spec 07) and
# the multi-agent review (jobs/review.py, spec 08a).
# Once a minute it re-queues documents whose job was lost, ends lost single agent runs,
# and resumes reviews whose worker died (the review sweep, spec 08b).
# When Redis goes away, it waits and carries on when Redis is back (jobs/redis_retry.py).

import asyncio
import functools
import logging
from concurrent.futures import ProcessPoolExecutor
from functools import partial

from arq import Retry, cron, func

import ai.settings
import analysis_cache
import jobs.settings
from database.connection import set_query_limit
from jobs.agent import run_agent_job, sweep_agent_runs
from jobs.documents import SharedPool, process_document, sweep_documents
from jobs.indexing import INDEX_ARQ_MOST_TRIES, IndexingTurn, index_document, sweep_search_index
from jobs.queue import INDEX_DOCUMENT, PROCESS_DOCUMENT, RUN_AGENT, RUN_REVIEW
from jobs.redis_retry import WaitForRedis, worker_redis_settings
from jobs.review import run_review_job, sweep_review_runs
from jobs.settings import JobSettings, read_job_settings, read_worker_metrics_port
from jobs.time_limits import (
    DATABASE_WORK_SECONDS,
    JOBS_AT_ONCE,
    arq_agent_timeout,
    arq_index_timeout,
    arq_job_timeout,
    arq_review_timeout,
    llm_deadline_seconds,
)
from observability import metrics, tracing
from pdf.ocr import ocr_available
from pdf.parallel import PoolNotReady, new_pool, stop_pool

logger = logging.getLogger("jobs")

# The most runs arq allows for one job (see WorkerSettings.max_tries).
ARQ_SAFETY_MOST_TRIES = 50
# An agent run, single or review, is never run twice by arq: a lost single run is ended
# by the agent sweep (spec 07 R17); a lost review is resumed by the review sweep, which
# queues a NEW job with its own id (spec 08b).
AGENT_ARQ_MOST_TRIES = 1

# Check the settings when the worker starts: a wrong value stops it with a clear message.
# The job settings and the AI settings (the embedding model, spec 05 R8) have two
# different SettingsError classes, so both are caught.
try:
    SETTINGS = read_job_settings()
    METRICS_PORT = read_worker_metrics_port()
    ai.settings.read_settings()
    analysis_cache.cache_is_on()
    tracing.read_tracing_settings()
except jobs.settings.SettingsError as error:
    raise SystemExit(f"Worker settings in .env: {error}") from None
except ai.settings.SettingsError as error:
    raise SystemExit(f"Worker settings in .env: {error}") from None
except tracing.TracingSettingsError as error:
    raise SystemExit(f"Worker settings in .env: {error}") from None


# One object for the whole worker: all its Redis connections wait together.
WAIT_FOR_REDIS = WaitForRedis()


# Show the "jobs" log lines (one per job) in the worker's output.
# The arq command sets up only its own "arq" logger, so we set up ours here.
def set_up_job_logging() -> None:
    job_logger = logging.getLogger("jobs")
    job_logger.setLevel(logging.INFO)
    if not job_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s: %(message)s", "%H:%M:%S"))
        job_logger.addHandler(handler)
    # Our handler prints the line; the root logger must not print it a second time.
    job_logger.propagate = False


# Show the info lines of the ai package (one "embedding call" line per model call,
# spec 05 R9) in the worker's output, the same way main.py does for the API.
# The root logger has no handler under arq, so nothing is printed twice, and the
# lines still go up to it, where tests read them with caplog.
def set_up_ai_logging() -> None:
    ai_logger = logging.getLogger("ai")
    ai_logger.setLevel(logging.INFO)
    if not ai_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s: %(message)s"))
        ai_logger.addHandler(handler)


# Start the page-reading pool, or return None when it does not start in time.
# None means "no usable pool": the first job tries to start one again
# (jobs/documents.py, current_pool), so a slow start never stops the worker.
async def start_first_pool() -> ProcessPoolExecutor | None:
    try:
        # Starting the processes takes about a second, so it runs in a thread.
        return await asyncio.to_thread(new_pool)
    except PoolNotReady as error:
        logger.warning("The page-reading pool did not start: %s The first job tries again.", error)
        return None


# One WARNING at start when OCR is on but Tesseract is not installed (spec 03a, R7).
# Scanned pages are then listed as not read; nothing fails. With OCR=off, no warning.
OCR_MISSING = (
    "OCR is not available: install tesseract-ocr and tesseract-ocr-eng. "
    "Scanned pages will not be read."
)


def warn_if_ocr_missing(settings: JobSettings) -> None:
    if not settings.ocr_on:
        return
    if not ocr_available():
        logger.warning(OCR_MISSING)


# The worker's own metrics page for Prometheus (spec 11c, R6), on 127.0.0.1 only.
# An empty WORKER_METRICS_PORT means no page.
def start_metrics_page() -> None:
    if METRICS_PORT is not None:
        metrics.start_worker_metrics_server(METRICS_PORT)


# Runs once when the worker starts: logging, the process pool, then the first sweep.
async def startup(ctx: dict) -> None:
    # Before the first query: the worker may wait longer for the database than the API.
    set_query_limit(DATABASE_WORK_SECONDS)
    set_up_job_logging()
    set_up_ai_logging()
    # Spec 11d: with TRACING=on, the jobs' spans go to Jaeger as "finsight-worker".
    tracing.set_up_tracing("finsight-worker")
    # One WARNING when LLM_PROMPTS_FOLDER points at another prompts folder (spec 09a, R12).
    ai.settings.warn_if_prompts_folder_changed(logging.getLogger("ai.settings"))
    # arq runs this function in its main task, which ends when the worker must stop.
    main_task = asyncio.current_task()
    if "redis" in ctx:
        WAIT_FOR_REDIS.start(ctx["redis"].connection_pool, main_task, WorkerSettings.cron_jobs)
    main_task.add_done_callback(partial(stop_pool_without_redis, ctx))
    ctx["settings"] = SETTINGS
    warn_if_ocr_missing(SETTINGS)
    start_metrics_page()
    if SETTINGS.processing_delay_seconds > 0:
        logger.warning(
            "PROCESSING_DELAY_SECONDS is %g: every job waits on purpose. Use this only for evals.",
            SETTINGS.processing_delay_seconds,
        )

    # One shared object, because arq gives each job its own copy of ctx.
    ctx["shared_pool"] = SharedPool(await start_first_pool())
    # The one indexing turn: only one job of this worker embeds at a time (spec 05, R11).
    ctx["indexing"] = IndexingTurn()

    # Pick up documents uploaded while no worker ran (or while Redis was down).
    # A failed sweep must not stop the worker: the next one runs within a minute.
    try:
        await sweep_documents(ctx)
    except Exception as error:
        logger.warning("The startup sweep failed: %s", type(error).__name__)
    # Then documents that still need a search index.
    try:
        await sweep_search_index(ctx)
    except Exception as error:
        logger.warning("The startup index sweep failed: %s", type(error).__name__)
    # Then agent runs lost when the last worker stopped (spec 07, R17).
    try:
        await sweep_agent_runs(ctx)
    except Exception as error:
        logger.warning("The startup agent sweep failed: %s", type(error).__name__)
    # Then reviews whose worker died: resumed from their last checkpoint (spec 08b).
    try:
        await sweep_review_runs(ctx)
    except Exception as error:
        logger.warning("The startup review sweep failed: %s", type(error).__name__)


# Runs when the worker is asked to stop. arq calls shutdown (below) only after it has
# talked to Redis, so while Redis is away the reading processes are stopped here.
def stop_pool_without_redis(ctx: dict, main_task: asyncio.Task) -> None:
    # Not cancelled: the worker stops because of an error, and arq first lets the running
    # reads finish and be saved.
    if not main_task.cancelled():
        return
    if WAIT_FOR_REDIS.away and "shared_pool" in ctx:
        stop_pool(ctx["shared_pool"].pool)


# Runs once when the worker stops.
async def shutdown(ctx: dict) -> None:
    if "shared_pool" in ctx:
        stop_pool(ctx["shared_pool"].pool)
    # Send the spans still waiting (spec 11d).
    tracing.stop_tracing()


# Wraps a job function so each run is counted in finsight_jobs_total (spec 11c): arq's
# own job hooks do not get the job's name or how it ended. The result is one of four
# words: ok (it returned), retry (arq.Retry, a normal "try again later"), timeout (the
# job was cancelled: arq's time limit, or the worker stopping) or error. Every error is
# raised again, so arq handles it exactly as before. The original function stays in
# __wrapped__ (functools.wraps).
def counted_job(name: str, job_function):
    @functools.wraps(job_function)
    async def run_and_count(*arguments, **keywords):
        # Spec 11d: each job is a new trace, a root span named after the job.
        start_attributes = job_span_attributes(name, arguments)
        with tracing.span("job " + name, start_attributes, not_errors=(Retry,)) as job_span:
            try:
                result = await job_function(*arguments, **keywords)
            except Retry:
                end_job(name, "retry", job_span)
                raise
            except (asyncio.CancelledError, TimeoutError):
                end_job(name, "timeout", job_span)
                raise
            except Exception:
                end_job(name, "error", job_span)
                raise
            end_job(name, "ok", job_span)
            return result

    return run_and_count


def end_job(name: str, result: str, job_span) -> None:
    metrics.count_job(name, result)
    job_span.set_attributes({"finsight.result": result})


# The start attributes of a job span: the job, arq's try number and the job's id
# argument (a document id, or a run id for the agent and review jobs). Nothing else.
def job_span_attributes(name: str, arguments: tuple) -> dict:
    attributes = {"finsight.job": name}
    if len(arguments) == 0:
        return attributes
    ctx = arguments[0]
    if isinstance(ctx, dict) and isinstance(ctx.get("job_try"), int):
        attributes["finsight.try"] = ctx["job_try"]
    if len(arguments) < 2:
        return attributes
    id_key = "finsight.document_id"
    if name == RUN_AGENT or name == RUN_REVIEW:
        id_key = "finsight.run_id"
    attributes[id_key] = str(arguments[1])
    return attributes


# The worker's job functions, built from the given settings (spec 05, R15).
# arq's lock on a running job is the longest of these timeouts plus 10 seconds
# (jobs/time_limits.py, worker_lock_seconds); the sweeps rely on that.
def worker_functions(settings: JobSettings) -> list:
    reading = func(
        counted_job(PROCESS_DOCUMENT, process_document),
        name=PROCESS_DOCUMENT,
        timeout=arq_job_timeout(settings.job_timeout_seconds),
    )
    # A high cap of its own: arq counts every busy-turn Retry as a try (R11).
    indexing = func(
        counted_job(INDEX_DOCUMENT, index_document),
        name=INDEX_DOCUMENT,
        timeout=arq_index_timeout(settings.index_timeout_seconds),
        max_tries=INDEX_ARQ_MOST_TRIES,
    )
    # The memo agent (spec 07, R13): its own time limit plus one more step.
    agent = func(
        counted_job(RUN_AGENT, run_agent_job),
        name=RUN_AGENT,
        timeout=arq_agent_timeout(settings.agent_timeout_seconds, llm_deadline_seconds()),
        max_tries=AGENT_ARQ_MOST_TRIES,
    )
    # The multi-agent review (spec 08b, S6): its own time limit plus one more step and
    # the checkpoint saves after the deadline. 570 s at the defaults.
    review = func(
        counted_job(RUN_REVIEW, run_review_job),
        name=RUN_REVIEW,
        timeout=arq_review_timeout(settings.agent_timeout_seconds, llm_deadline_seconds()),
        max_tries=AGENT_ARQ_MOST_TRIES,
    )
    return [reading, indexing, agent, review]


class WorkerSettings:
    """What the arq command reads to start the worker (spec 04 R8, spec 05 R15)."""

    functions = worker_functions(SETTINGS)
    # The four sweeps every minute, at second 0: documents, the search index, single
    # agent runs and reviews (spec 08b).
    cron_jobs = [
        cron(sweep_documents, second=0),
        cron(sweep_search_index, second=0),
        cron(sweep_agent_runs, second=0),
        cron(sweep_review_runs, second=0),
    ]
    on_startup = startup
    on_shutdown = shutdown
    # When Redis goes away, the worker waits for it instead of stopping (jobs/redis_retry.py).
    redis_settings = worker_redis_settings(SETTINGS.redis_url, WAIT_FOR_REDIS)
    # Four files at a time, the same as the number of reading processes.
    # They take turns to read in the pool (jobs/documents.py, SharedPool).
    max_jobs = JOBS_AT_ONCE
    # arq counts every Retry as a try, also the ones where our job gave its try back
    # (a busy pool, a database error). The document's own tries column already stops
    # a bad file after 3 real tries, so this is only a high safety cap against an
    # endless loop. A low cap would let arq drop a good file, left "processing".
    max_tries = ARQ_SAFETY_MOST_TRIES
    # Results are in the database, so Redis keeps none.
    keep_result = 0
    # A job stopped by Ctrl+C or SIGTERM is run again.
    retry_jobs = True
    # The timeout of the cron sweeps (each function above has its own). It is the
    # reading job's timeout, 4 x JOB_TIMEOUT_SECONDS + 2 x 30 + 30 seconds
    # (jobs/time_limits.py), so it never raises arq's lock above worker_lock_seconds.
    job_timeout = arq_job_timeout(SETTINGS.job_timeout_seconds)
