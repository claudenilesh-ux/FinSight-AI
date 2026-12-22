# The queue: the API puts a "read this document" job on Redis, and the worker
# (worker.py) takes it from there.
#
# The routes never talk to Redis directly. They ask FastAPI for a queue (get_queue),
# so the tests can swap in FakeQueue and never need Redis.

import asyncio
import logging
from typing import Annotated
from uuid import UUID

import redis
from arq.connections import RedisSettings, create_pool
from fastapi import Depends
from redis.connection import parse_url

from jobs.settings import SettingsError, read_redis_url

logger = logging.getLogger("jobs")

# The name of the job function in jobs/documents.py.
PROCESS_DOCUMENT = "process_document"
# The name of the search index job in jobs/indexing.py (spec 05).
INDEX_DOCUMENT = "index_document"
# The name of the memo agent job in jobs/agent.py (spec 07).
RUN_AGENT = "run_agent"
# The name of the multi-agent review job in jobs/review.py (spec 08a).
RUN_REVIEW = "run_review"
# The API gives up on Redis after this long, so an upload still answers quickly.
ENQUEUE_DEADLINE_SECONDS = 1.5
# The health check waits at most this long for Redis.
HEALTH_TIMEOUT_SECONDS = 3


# One job id per document. Queuing the same document twice gives the same id,
# so arq keeps only one job for it.
def job_id_for(document_id: UUID | str) -> str:
    return f"process-document:{document_id}"


# The same for the search index job: one job id per document.
def index_job_id_for(document_id: UUID | str) -> str:
    return f"index-document:{document_id}"


# The same for the agent job: one job id per run.
def agent_job_id_for(run_id: UUID | str) -> str:
    return f"agent-run:{run_id}"


# The same for the review job: one job id per review run (spec 08a, R1).
def review_job_id_for(run_id: UUID | str) -> str:
    return f"review-run:{run_id}"


# The resume job of a review run claimed by the sweep (spec 08b, R12): one job id per
# claim, so arq never takes a resume for a retry of the dead job. Only the run id and
# the claim number: never the lease token (S1), which arq would write in its log.
def review_resume_job_id_for(run_id: UUID | str, claim: int) -> str:
    return f"review-run:{run_id}:claim-{claim}"


# Redis settings for the API: try once, and wait at most 1 second for a connection.
def api_redis_settings() -> RedisSettings:
    settings = RedisSettings.from_dsn(read_redis_url())
    settings.conn_retries = 0
    settings.conn_timeout = 1
    return settings


# Open a short-lived connection, put the job on the queue, close the connection.
async def put_job(document_id: UUID, settings: RedisSettings) -> None:
    connection = await create_pool(settings)
    try:
        await connection.enqueue_job(
            PROCESS_DOCUMENT, str(document_id), _job_id=job_id_for(document_id)
        )
    finally:
        await connection.aclose()


# Queue the background job for one document. Returns False when Redis cannot be reached;
# the document then stays "queued" and the worker's sweep picks it up later.
# Sync, for the routes: FastAPI runs a sync route in a thread with no event loop,
# so asyncio.run can start one here.
def enqueue_document(document_id: UUID) -> bool:
    # Step 1: read REDIS_URL and build the connection settings.
    try:
        settings = api_redis_settings()
    except SettingsError as error:
        # A wrong REDIS_URL. The upload still answers; the message says what to fix.
        logger.warning("Could not queue document %s: %s", document_id, error)
        return False
    except (RuntimeError, ValueError) as error:
        # Anything else arq refuses in the address.
        logger.warning("Could not queue document %s: %s", document_id, type(error).__name__)
        return False

    # Step 2: connect and put the job on the queue, within the deadline.
    try:
        asyncio.run(asyncio.wait_for(put_job(document_id, settings), ENQUEUE_DEADLINE_SECONDS))
    except (OSError, redis.RedisError, TimeoutError) as error:
        # Only the id and the kind of error: never anything from the file.
        logger.warning(
            "Could not queue document %s: %s. The worker's sweep will pick it up.",
            document_id,
            type(error).__name__,
        )
        return False
    return True


# Open a short-lived connection, put one run's job on the queue, close the connection.
#   function_name  RUN_AGENT or RUN_REVIEW
#   job_id         agent_job_id_for(run_id), review_job_id_for(run_id) or
#                  review_resume_job_id_for(run_id, claim)
#   claim          None for a first job; the claim number of a review resume (spec 08b)
async def put_run_job(
    function_name: str, run_id: UUID, job_id: str, settings: RedisSettings, claim=None
):
    connection = await create_pool(settings)
    try:
        if claim is None:
            await connection.enqueue_job(function_name, str(run_id), _job_id=job_id)
        else:
            await connection.enqueue_job(function_name, str(run_id), claim, _job_id=job_id)
    finally:
        await connection.aclose()


# Queue the job of one run (spec 07 R1, spec 08a R1). Returns False when Redis cannot
# be reached; the route then ends the run with "queue_unavailable" and answers 503.
# Sync, like enqueue_document, for the same reason.
def enqueue_run_job(function_name: str, run_id: UUID, job_id: str, claim=None) -> bool:
    # Step 1: read REDIS_URL and build the connection settings.
    try:
        settings = api_redis_settings()
    except SettingsError as error:
        logger.warning("Could not queue agent run %s: %s", run_id, error)
        return False
    except (RuntimeError, ValueError) as error:
        logger.warning("Could not queue agent run %s: %s", run_id, type(error).__name__)
        return False

    # Step 2: connect and put the job on the queue, within the deadline.
    job = put_run_job(function_name, run_id, job_id, settings, claim)
    try:
        asyncio.run(asyncio.wait_for(job, ENQUEUE_DEADLINE_SECONDS))
    except (OSError, redis.RedisError, TimeoutError) as error:
        logger.warning("Could not queue agent run %s: %s", run_id, type(error).__name__)
        return False
    return True


# Queue the memo agent's job for one single run (spec 07).
def enqueue_agent_run(run_id: UUID) -> bool:
    return enqueue_run_job(RUN_AGENT, run_id, agent_job_id_for(run_id))


# Queue the review's job for one review run (spec 08a).
def enqueue_review_run(run_id: UUID) -> bool:
    return enqueue_run_job(RUN_REVIEW, run_id, review_job_id_for(run_id))


# Queue the resume job of a review run the sweep claimed (spec 08b, R12). The job gets
# the run id and the claim number (an int), never a lease token (S1).
def enqueue_review_resume(run_id: UUID, claim: int) -> bool:
    job_id = review_resume_job_id_for(run_id, claim)
    return enqueue_run_job(RUN_REVIEW, run_id, job_id, claim)


# The Redis client for the health check, with at most 3 seconds for each wait.
# Options written in REDIS_URL (for example ?socket_timeout=60) would win over options
# given to from_url, so the address is read first and the two timeouts are set after
# it (GitHub review R-15). Nothing connects here.
def health_check_client(redis_url: str) -> redis.Redis:
    # For example {"host": "127.0.0.1", "port": 6379, "db": 3, "socket_timeout": 60.0}.
    # A rediss:// address also gives "connection_class": the TLS connection.
    options = parse_url(redis_url)
    options["socket_timeout"] = HEALTH_TIMEOUT_SECONDS
    options["socket_connect_timeout"] = HEALTH_TIMEOUT_SECONDS
    # The pool takes connection_class itself and gives every other option to the
    # connection. An unknown option (?foo=bar) raises TypeError on ping, below.
    connection_pool = redis.ConnectionPool(**options)
    return redis.Redis(connection_pool=connection_pool)


# The health check: a Redis PING on its own connection, with a 3 second timeout.
def queue_is_reachable() -> bool:
    try:
        client = health_check_client(read_redis_url())
    except SettingsError as error:
        # A wrong REDIS_URL: the message says what to fix.
        logger.warning("The queue is not reachable: %s", error)
        return False
    except (RuntimeError, ValueError) as error:
        logger.warning("The queue is not reachable: %s", type(error).__name__)
        return False
    try:
        client.ping()
    except (OSError, redis.RedisError, TypeError) as error:
        # TypeError is the last guard: an option the client does not know.
        # read_redis_url already refuses those, so this should not happen.
        logger.warning("The queue is not reachable: %s", type(error).__name__)
        return False
    finally:
        # Close the client and its connections: the client did not open its own pool.
        client.close()
        client.connection_pool.disconnect()
    return True


class RedisQueue:
    """The real queue, on Redis. The routes get it from get_queue."""

    def enqueue_document(self, document_id: UUID) -> bool:
        return enqueue_document(document_id)

    def enqueue_agent_run(self, run_id: UUID) -> bool:
        return enqueue_agent_run(run_id)

    def enqueue_review_run(self, run_id: UUID) -> bool:
        return enqueue_review_run(run_id)

    def enqueue_review_resume(self, run_id: UUID, claim: int) -> bool:
        return enqueue_review_resume(run_id, claim)

    def queue_is_reachable(self) -> bool:
        return queue_is_reachable()


class FakeQueue:
    """A queue for tests: it only writes down which documents and runs were queued."""

    def __init__(self) -> None:
        self.enqueued: list[UUID] = []
        # Single runs (run_agent) and review runs (run_review), each in its own list.
        self.enqueued_runs: list[UUID] = []
        self.enqueued_reviews: list[UUID] = []
        # Review resumes queued by the review sweep: (run id, claim number) (spec 08b).
        self.enqueued_resumes: list[tuple[UUID, int]] = []
        # A test sets this to False to act as if Redis were down.
        self.reachable = True

    def enqueue_document(self, document_id: UUID) -> bool:
        if not self.reachable:
            return False
        self.enqueued.append(document_id)
        return True

    def enqueue_agent_run(self, run_id: UUID) -> bool:
        if not self.reachable:
            return False
        self.enqueued_runs.append(run_id)
        return True

    def enqueue_review_run(self, run_id: UUID) -> bool:
        if not self.reachable:
            return False
        self.enqueued_reviews.append(run_id)
        return True

    def enqueue_review_resume(self, run_id: UUID, claim: int) -> bool:
        if not self.reachable:
            return False
        self.enqueued_resumes.append((run_id, claim))
        return True

    def queue_is_reachable(self) -> bool:
        return self.reachable


# The FastAPI dependency. Tests replace it with app.dependency_overrides.
def get_queue() -> RedisQueue:
    return RedisQueue()


# A short name for "the queue that FastAPI gives us", like DbSession.
JobQueue = Annotated[RedisQueue, Depends(get_queue)]
