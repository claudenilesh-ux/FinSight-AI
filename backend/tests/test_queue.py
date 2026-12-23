# Tests for the queue, the job settings and the worker settings
# (spec 04: R3, R8, R9, R13, R17). Tests that need a real Redis use database 3 only.

import asyncio
import logging
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import redis
from arq.connections import RedisSettings, create_pool
from arq.jobs import Job
from arq.worker import Worker, create_worker
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import jobs.queue as queue_module
import worker
from database.connection import engine
from database.tables import CaseRow, DocumentRow
from jobs.agent import run_agent_job, sweep_agent_runs
from jobs.documents import SharedPool, process_document, sweep_documents
from jobs.indexing import IndexingTurn, index_document, sweep_search_index
from jobs.queue import (
    RUN_REVIEW,
    api_redis_settings,
    FakeQueue,
    RedisQueue,
    enqueue_document,
    enqueue_review_resume,
    enqueue_review_run,
    get_queue,
    job_id_for,
    queue_is_reachable,
    review_job_id_for,
    review_resume_job_id_for,
)
from jobs.review import run_review_job, sweep_review_runs
from jobs.settings import JobSettings, SettingsError, read_job_settings
from jobs.time_limits import worker_lock_seconds
from main import app
from pdf.parallel import PoolNotReady
from pdf.reader import extract_pages, read_document

BACKEND = Path(__file__).parents[1]
SAMPLE = (Path(__file__).parents[2] / "samples" / "dubai-star-trading-2025.pdf").read_bytes()
CLOSED_PORT_URL = "redis://127.0.0.1:1/3"
api_client = TestClient(app)


# An empty Redis database 3 for one test. Never touches any other database.
@pytest.fixture
def test_redis():
    url = os.environ["REDIS_URL"]
    assert url.endswith("/3")
    client = redis.Redis.from_url(url)
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


def new_document() -> str:
    with Session(engine) as session:
        case = CaseRow(
            company_name="Dubai Star Trading LLC",
            requested_amount=Decimal("250000"),
            currency="AED",
            loan_months=36,
            interest_rate=Decimal("8"),
        )
        session.add(case)
        session.flush()
        document = DocumentRow(
            case_id=case.id,
            filename="statement.pdf",
            sha256=uuid4().hex,
            size_bytes=len(SAMPLE),
            pages_without_text=[],
            content=SAMPLE,
        )
        session.add(document)
        session.commit()
        return document.id


async def read_in_thread(content, pool):
    return await asyncio.to_thread(read_document, content)


# ---------- Job settings (R17) ----------


def test_job_settings_have_safe_defaults(monkeypatch):
    monkeypatch.delenv("JOB_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("PROCESSING_DELAY_SECONDS", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    settings = read_job_settings()
    assert settings.job_timeout_seconds == 120
    assert settings.processing_delay_seconds == 0
    assert settings.redis_url == "redis://127.0.0.1:6379/0"


@pytest.mark.parametrize("value", ["5", "600", "120", "7.5"])
def test_job_timeout_inside_the_limits_is_accepted(monkeypatch, value):
    monkeypatch.setenv("JOB_TIMEOUT_SECONDS", value)
    assert read_job_settings().job_timeout_seconds == float(value)


@pytest.mark.parametrize("value", ["4.9", "601", "0", "-1", "abc", "", "nan", "inf"])
def test_a_wrong_job_timeout_gives_a_clear_error(monkeypatch, value):
    monkeypatch.setenv("JOB_TIMEOUT_SECONDS", value)
    with pytest.raises(SettingsError, match="JOB_TIMEOUT_SECONDS"):
        read_job_settings()


@pytest.mark.parametrize("value", ["0", "30", "6"])
def test_processing_delay_inside_the_limits_is_accepted(monkeypatch, value):
    monkeypatch.setenv("PROCESSING_DELAY_SECONDS", value)
    assert read_job_settings().processing_delay_seconds == float(value)


@pytest.mark.parametrize("value", ["-0.1", "30.1", "abc", "nan"])
def test_a_wrong_processing_delay_gives_a_clear_error(monkeypatch, value):
    monkeypatch.setenv("PROCESSING_DELAY_SECONDS", value)
    with pytest.raises(SettingsError, match="PROCESSING_DELAY_SECONDS"):
        read_job_settings()


def test_the_worker_does_not_start_with_a_wrong_setting():
    env = {**os.environ, "JOB_TIMEOUT_SECONDS": "1"}
    result = subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "JOB_TIMEOUT_SECONDS must be between 5 and 600 seconds" in result.stderr
    # A clear message, not a long traceback.
    assert "Traceback" not in result.stderr


# A REDIS_URL that is not a usable Redis address (GitHub review R-4).
WRONG_REDIS_URLS = [
    "localhost:6379",
    "127.0.0.1:6379/0",
    "http://127.0.0.1:6379/0",
    "redis://127.0.0.1:abc/0",
    "redis:/127.0.0.1:6379/0",
    "",
    # An option the Redis client does not know (GitHub review R-4, still open).
    "redis://127.0.0.1:6379/0?foo=bar",
    "redis://127.0.0.1:6379/0?foo=bar&socket_timeout=5",
    # A known option with a value that is not a number.
    "redis://127.0.0.1:6379/0?socket_timeout=abc",
]


GOOD_REDIS_URLS = [
    "redis://127.0.0.1:6379/0",
    "rediss://example.com:6380/1",
    "redis://:pw@127.0.0.1:6379/3",
    # An option the Redis client knows.
    "redis://127.0.0.1:6379/0?socket_timeout=5",
]


@pytest.mark.parametrize("value", GOOD_REDIS_URLS)
def test_a_redis_url_with_redis_or_rediss_is_accepted(monkeypatch, value):
    monkeypatch.setenv("REDIS_URL", value)
    assert read_job_settings().redis_url == value


@pytest.mark.parametrize("value", WRONG_REDIS_URLS)
def test_a_wrong_redis_url_gives_a_clear_error(monkeypatch, value):
    monkeypatch.setenv("REDIS_URL", value)
    with pytest.raises(SettingsError, match="REDIS_URL must be a Redis address"):
        read_job_settings()


# The address can hold a password, so the message never repeats it.
@pytest.mark.parametrize("value", ["redis://:secret-word@127.0.0.1:abc/0", "redis://:secret-word@127.0.0.1:6379/0?foo=bar"])
def test_a_wrong_redis_url_is_not_repeated_in_the_error(monkeypatch, value):
    monkeypatch.setenv("REDIS_URL", value)
    with pytest.raises(SettingsError) as error:
        read_job_settings()
    assert "secret-word" not in str(error.value)


@pytest.mark.parametrize("value", ["localhost:6379", "redis://127.0.0.1:6379/0?foo=bar"])
def test_the_worker_does_not_start_with_a_wrong_redis_url(value):
    env = {**os.environ, "REDIS_URL": value}
    result = subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "REDIS_URL must be a Redis address" in result.stderr
    assert "Traceback" not in result.stderr


# ---------- Worker settings (R8) ----------


def test_worker_settings():
    settings = worker.WorkerSettings
    # The four jobs (spec 05, R15; spec 07, R13; spec 08a, R13). Each function's own timeout
    # and tries are checked in test_indexing.py and test_agent_job.py.
    names = []
    coroutines = []
    for function in settings.functions:
        names.append(function.name)
        # Each job is wrapped so it is counted (spec 11c); the original is __wrapped__.
        coroutines.append(function.coroutine.__wrapped__)
    assert names == ["process_document", "index_document", "run_agent", "run_review"]
    assert coroutines == [process_document, index_document, run_agent_job, run_review_job]
    assert settings.max_jobs == 4
    # A high safety cap: the document's tries column decides, this only stops an endless loop.
    assert settings.max_tries == 50
    assert settings.keep_result == 0
    assert settings.retry_jobs is True
    # conftest.py sets JOB_TIMEOUT_SECONDS=120. The backstop covers the wait for a
    # reading turn (3 x 120), the read (120), two pool starts (2 x 30) and the database steps (30).
    assert settings.job_timeout == 570
    assert settings.on_startup is worker.startup
    assert settings.on_shutdown is worker.shutdown
    # The worker uses the Redis database from REDIS_URL, and waits when Redis is away
    # (test_redis_retry.py).
    assert settings.redis_settings.database == 3
    assert settings.redis_settings.conn_retries == RedisSettings().conn_retries


def test_every_sweep_runs_every_minute():
    # Four sweeps; the fourth resumes reviews whose worker died (spec 08b, R11).
    [sweep, index_sweep, agent_sweep, review_sweep] = worker.WorkerSettings.cron_jobs
    assert sweep.coroutine is sweep_documents
    assert index_sweep.coroutine is sweep_search_index
    assert agent_sweep.coroutine is sweep_agent_runs
    assert review_sweep.coroutine is sweep_review_runs
    for cron_job in [sweep, index_sweep, agent_sweep, review_sweep]:
        assert cron_job.second == 0
        assert cron_job.minute is None


def test_arqs_lock_on_a_running_job_covers_the_whole_job():
    # arq builds its worker inside a running event loop.
    async def build_worker():
        return create_worker(worker.WorkerSettings, handle_signals=False)

    arq_worker = asyncio.run(build_worker())
    # One lock for every job of the worker: the longest timeout (the index job's 750 s
    # at INDEX_TIMEOUT_SECONDS=600) plus 10 (spec 05, R15).
    assert arq_worker.in_progress_timeout_s == 750 + 10
    assert worker_lock_seconds(worker.SETTINGS) == 760
    # JOB_TIMEOUT_SECONDS=120 with INDEX_TIMEOUT_SECONDS=60: the reading job's 570 s wins.
    shorter_index = JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=120,
        processing_delay_seconds=0,
        index_timeout_seconds=60,
    )
    assert worker_lock_seconds(shorter_index) == 580


# ---------- Startup and logging (R9, R13, R17) ----------


class StartupFakes:
    """Replaces the slow parts of startup: no real pool and no real sweep (the review
    sweep too, spec 08b M17)."""

    def __init__(self, monkeypatch, sweep_fails: bool = False, pool_fails: bool = False):
        self.sweeps = 0
        self.sweep_fails = sweep_fails
        self.pool_fails = pool_fails
        monkeypatch.setattr(worker, "new_pool", self.new_pool)
        monkeypatch.setattr(worker, "sweep_documents", self.sweep)
        monkeypatch.setattr(worker, "sweep_search_index", self.index_sweep)
        monkeypatch.setattr(worker, "sweep_review_runs", self.review_sweep)
        self.index_sweeps = 0
        self.review_sweeps = 0

    async def review_sweep(self, ctx):
        self.review_sweeps = self.review_sweeps + 1
        if self.sweep_fails:
            raise redis.ConnectionError("down")
        return 0

    async def index_sweep(self, ctx):
        self.index_sweeps = self.index_sweeps + 1
        if self.sweep_fails:
            raise redis.ConnectionError("down")
        return 0

    def new_pool(self):
        if self.pool_fails:
            raise PoolNotReady("The page-reading processes did not start in time.")
        return "a pool"

    async def sweep(self, ctx):
        self.sweeps = self.sweeps + 1
        if self.sweep_fails:
            raise redis.ConnectionError("down")
        return 0


def test_startup_creates_the_pool_and_sweeps(monkeypatch):
    fakes = StartupFakes(monkeypatch)
    ctx = {}
    asyncio.run(worker.startup(ctx))
    assert isinstance(ctx["shared_pool"], SharedPool)
    assert ctx["shared_pool"].pool == "a pool"
    assert ctx["shared_pool"].generation == 0
    assert ctx["settings"] == worker.SETTINGS
    assert isinstance(ctx["indexing"], IndexingTurn)
    assert fakes.sweeps == 1
    assert fakes.index_sweeps == 1
    assert fakes.review_sweeps == 1

    # The "jobs" logger shows info lines in the real worker's output.
    job_logger = logging.getLogger("jobs")
    assert job_logger.level == logging.INFO
    assert len(job_logger.handlers) == 1
    # So does the "ai" logger: one "embedding call" line per model call (spec 05, R9).
    ai_logger = logging.getLogger("ai")
    assert ai_logger.level == logging.INFO
    assert len(ai_logger.handlers) == 1
    # Running startup again adds no second handler (no doubled lines).
    asyncio.run(worker.startup({}))
    assert len(job_logger.handlers) == 1
    assert len(ai_logger.handlers) == 1


# A pool that does not start in time must not stop the worker (GitHub review N-2).
# The worker starts with no pool, and the first job tries to start one again.
def test_a_pool_that_does_not_start_does_not_stop_the_worker(monkeypatch, caplog):
    fakes = StartupFakes(monkeypatch, pool_fails=True)
    ctx = {}
    with caplog.at_level(logging.WARNING, logger="jobs"):
        asyncio.run(worker.startup(ctx))
    assert isinstance(ctx["shared_pool"], SharedPool)
    assert ctx["shared_pool"].pool is None
    assert "The first job tries again" in caplog.text
    # The sweep still runs.
    assert fakes.sweeps == 1
    # Stopping a worker that has no pool is fine too.
    asyncio.run(worker.shutdown(ctx))


def test_a_failed_startup_sweep_does_not_stop_the_worker(monkeypatch):
    fakes = StartupFakes(monkeypatch, sweep_fails=True)
    asyncio.run(worker.startup({}))
    assert fakes.sweeps == 1
    # The index sweep still runs after a failed documents sweep.
    assert fakes.index_sweeps == 1
    # And the review sweep after them (spec 08b).
    assert fakes.review_sweeps == 1


def test_a_failed_startup_review_sweep_is_logged_by_its_type(monkeypatch, caplog):
    fakes = StartupFakes(monkeypatch, sweep_fails=True)
    monkeypatch.setattr(logging.getLogger("jobs"), "propagate", True)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        asyncio.run(worker.startup({}))
    assert fakes.review_sweeps == 1
    assert "The startup review sweep failed: ConnectionError" in caplog.text


def test_a_processing_delay_logs_a_warning(monkeypatch, caplog):
    StartupFakes(monkeypatch)
    delayed = JobSettings(redis_url="redis://unused", job_timeout_seconds=10, processing_delay_seconds=6)
    monkeypatch.setattr(worker, "SETTINGS", delayed)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        asyncio.run(worker.startup({}))
    assert "PROCESSING_DELAY_SECONDS is 6" in caplog.text


def test_no_warning_without_a_delay(monkeypatch, caplog):
    StartupFakes(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        asyncio.run(worker.startup({}))
    assert "PROCESSING_DELAY_SECONDS" not in caplog.text


# ---------- The queue (R3) ----------


def test_the_fake_queue_writes_down_ids():
    queue = FakeQueue()
    document_id = uuid4()
    assert queue.enqueue_document(document_id) is True
    assert queue.enqueued == [document_id]
    assert queue.queue_is_reachable() is True
    queue.reachable = False
    assert queue.enqueue_document(uuid4()) is False
    assert queue.enqueued == [document_id]
    assert queue.queue_is_reachable() is False


def test_the_fake_queue_writes_down_review_runs_apart():
    queue = FakeQueue()
    run_id = uuid4()
    assert queue.enqueue_review_run(run_id) is True
    assert queue.enqueued_reviews == [run_id]
    assert queue.enqueued_runs == []
    queue.reachable = False
    assert queue.enqueue_review_run(uuid4()) is False
    assert queue.enqueued_reviews == [run_id]


def test_enqueue_puts_one_review_job_per_run_on_redis(test_redis):
    run_id = uuid4()
    assert review_job_id_for(run_id) == f"review-run:{run_id}"
    assert enqueue_review_run(run_id) is True
    # The same run again: still one job, with the same id.
    assert enqueue_review_run(run_id) is True
    assert test_redis.zrange("arq:queue", 0, -1) == [f"review-run:{run_id}".encode()]

    # The job names the function run_review and has the run id as its one argument.
    async def read_job():
        connection = await create_pool(api_redis_settings())
        try:
            job = Job(f"review-run:{run_id}", connection)
            return await job.info()
        finally:
            await connection.aclose()

    info = asyncio.run(read_job())
    assert info.function == RUN_REVIEW
    assert info.args == (str(run_id),)
    assert RedisQueue().enqueue_review_run(uuid4()) is True
    assert test_redis.zcard("arq:queue") == 2


def test_a_review_with_redis_down_is_not_queued(monkeypatch):
    monkeypatch.setenv("REDIS_URL", CLOSED_PORT_URL)
    started = time.monotonic()
    assert enqueue_review_run(uuid4()) is False
    assert time.monotonic() - started < 2


# ---------- The resume job of a review (spec 08b, R12) ----------


def test_the_resume_job_id_names_the_run_and_the_claim():
    run_id = uuid4()
    assert review_resume_job_id_for(run_id, 2) == f"review-run:{run_id}:claim-2"
    # The first job's id is unchanged.
    assert review_job_id_for(run_id) == f"review-run:{run_id}"


def test_the_fake_queue_writes_down_review_resumes_apart():
    queue = FakeQueue()
    run_id = uuid4()
    assert queue.enqueue_review_resume(run_id, 1) is True
    assert queue.enqueued_resumes == [(run_id, 1)]
    assert queue.enqueued_reviews == []
    queue.reachable = False
    assert queue.enqueue_review_resume(uuid4(), 2) is False
    assert queue.enqueued_resumes == [(run_id, 1)]


def test_a_resume_with_redis_down_is_not_queued(monkeypatch, caplog):
    monkeypatch.setenv("REDIS_URL", CLOSED_PORT_URL)
    monkeypatch.setattr(logging.getLogger("jobs"), "propagate", True)
    run_id = uuid4()
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="jobs"):
        assert enqueue_review_resume(run_id, 1) is False
    assert time.monotonic() - started < 2
    # One warning. After the worker's startup tests caplog can see the same record
    # twice (through two handlers), so the record objects are counted.
    records = []
    for record in caplog.records:
        if record not in records:
            records.append(record)
    assert len(records) == 1
    message = records[0].getMessage()
    # Only the run id and the type of the error.
    assert message.startswith(f"Could not queue agent run {run_id}: ")
    error_name = message.split(": ")[-1]
    assert error_name.isidentifier(), message


def test_enqueue_puts_one_resume_job_per_claim_on_redis(test_redis):
    run_id = uuid4()
    assert enqueue_review_resume(run_id, 1) is True
    # The same claim again: still one job. A new claim: a new job.
    assert enqueue_review_resume(run_id, 1) is True
    assert RedisQueue().enqueue_review_resume(run_id, 2) is True
    job_ids = sorted(test_redis.zrange("arq:queue", 0, -1))
    assert job_ids == [
        f"review-run:{run_id}:claim-1".encode(),
        f"review-run:{run_id}:claim-2".encode(),
    ]

    async def read_job(job_id):
        connection = await create_pool(api_redis_settings())
        try:
            return await Job(job_id, connection).info()
        finally:
            await connection.aclose()

    info = asyncio.run(read_job(f"review-run:{run_id}:claim-1"))
    assert info.function == RUN_REVIEW
    # Exactly the run id (a string) and the claim number (an int): never a token (S1).
    assert info.args == (str(run_id), 1)
    assert type(info.args[1]) is int
    assert info.kwargs == {}
    words = f"review-run:{run_id}:claim-1 {info.args}"
    assert uuids_in(words) == [str(run_id), str(run_id)]


# Every UUID written in the text.
def uuids_in(words: str) -> list[str]:
    import re

    pattern = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    return re.findall(pattern, words)


def test_get_queue_gives_the_real_queue():
    assert isinstance(get_queue(), RedisQueue)


def test_the_tests_use_the_fake_queue(fake_queue):
    from main import app

    assert app.dependency_overrides[get_queue]() is fake_queue


def test_enqueue_puts_one_job_per_document_on_redis(test_redis):
    document_id = uuid4()
    assert enqueue_document(document_id) is True
    # The same document again: still one job, with the same id.
    assert enqueue_document(document_id) is True
    assert job_id_for(document_id) == f"process-document:{document_id}"
    assert test_redis.exists(f"arq:job:process-document:{document_id}") == 1
    assert test_redis.zrange("arq:queue", 0, -1) == [f"process-document:{document_id}".encode()]
    assert RedisQueue().enqueue_document(uuid4()) is True
    assert test_redis.zcard("arq:queue") == 2


def test_the_api_tries_redis_once_and_waits_at_most_1_second():
    settings = api_redis_settings()
    assert settings.conn_retries == 0
    assert settings.conn_timeout == 1
    assert settings.database == 3


def test_enqueue_with_redis_down_answers_false_quickly(monkeypatch, caplog):
    monkeypatch.setenv("REDIS_URL", CLOSED_PORT_URL)
    document_id = uuid4()
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="jobs"):
        assert enqueue_document(document_id) is False
    assert time.monotonic() - started < 2
    assert str(document_id) in caplog.text
    assert "sweep" in caplog.text


def test_queue_is_reachable(test_redis, monkeypatch):
    assert queue_is_reachable() is True
    assert RedisQueue().queue_is_reachable() is True
    monkeypatch.setenv("REDIS_URL", CLOSED_PORT_URL)
    started = time.monotonic()
    assert queue_is_reachable() is False
    assert time.monotonic() - started < 3.5


# A wrong REDIS_URL is like a Redis that is down: False, never an error (GitHub review R-4).
@pytest.mark.parametrize("value", WRONG_REDIS_URLS)
def test_enqueue_with_a_wrong_redis_url_answers_false(monkeypatch, caplog, value):
    monkeypatch.setenv("REDIS_URL", value)
    document_id = uuid4()
    with caplog.at_level(logging.WARNING, logger="jobs"):
        assert enqueue_document(document_id) is False
    assert str(document_id) in caplog.text
    assert "REDIS_URL must be a Redis address" in caplog.text


@pytest.mark.parametrize("value", WRONG_REDIS_URLS)
def test_queue_is_not_reachable_with_a_wrong_redis_url(monkeypatch, caplog, value):
    monkeypatch.setenv("REDIS_URL", value)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        assert queue_is_reachable() is False
    assert "REDIS_URL must be a Redis address" in caplog.text


# Only reading REDIS_URL is guarded against RuntimeError and ValueError (GitHub review N-3).
# A bug inside the queue call itself is not hidden as "Redis is down".
def test_an_unexpected_error_while_queuing_is_not_hidden(monkeypatch):
    monkeypatch.setattr(queue_module, "put_job", put_job_with_a_bug)
    with pytest.raises(RuntimeError, match="a bug"):
        enqueue_document(uuid4())


async def put_job_with_a_bug(document_id, settings):
    raise RuntimeError("a bug")


# The last guard of the health check: a Redis client that refuses an option
# when it builds the connection gives False, never an error (GitHub review R-4).
def test_queue_is_not_reachable_when_the_client_refuses_an_option(monkeypatch, caplog):
    monkeypatch.setattr(queue_module, "read_redis_url", unchecked_url_with_unknown_option)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        assert queue_is_reachable() is False
    assert "TypeError" in caplog.text


def unchecked_url_with_unknown_option() -> str:
    return "redis://127.0.0.1:6379/0?foo=bar"


# Options in REDIS_URL must not make the health check wait longer than 3 seconds:
# the URL's own 60 second timeouts are replaced (GitHub review R-15).
def test_the_health_check_waits_at_most_3_seconds_whatever_the_url_says(test_redis, monkeypatch):
    url = os.environ["REDIS_URL"] + "?socket_timeout=60&socket_connect_timeout=60"
    monkeypatch.setenv("REDIS_URL", url)
    clients = []
    real_health_check_client = queue_module.health_check_client

    def recording_health_check_client(redis_url):
        client = real_health_check_client(redis_url)
        clients.append(client)
        return client

    monkeypatch.setattr(queue_module, "health_check_client", recording_health_check_client)
    assert queue_is_reachable() is True
    assert len(clients) == 1
    options = clients[0].connection_pool.connection_kwargs
    assert options["socket_timeout"] == 3
    assert options["socket_connect_timeout"] == 3
    # The rest of the address is kept: the same database.
    assert options["db"] == 3


# A rediss:// address keeps its TLS connection after the timeouts are replaced.
def test_the_health_check_client_keeps_tls_for_rediss():
    client = queue_module.health_check_client("rediss://127.0.0.1:6379/3?socket_timeout=60")
    try:
        assert client.connection_pool.connection_class is redis.connection.SSLConnection
        assert client.connection_pool.connection_kwargs["socket_timeout"] == 3
    finally:
        client.close()


# Through the API: the upload still answers 202 and waits as "queued", and the
# health check answers 200 with "queue": "unreachable", never a 500.
@pytest.mark.parametrize("value", ["localhost:6379", "redis://127.0.0.1:6379/0?foo=bar"])
def test_the_api_works_with_a_wrong_redis_url(monkeypatch, value):
    app.dependency_overrides.pop(get_queue)
    monkeypatch.setenv("REDIS_URL", value)
    with Session(engine) as session:
        case = CaseRow(
            company_name="Dubai Star Trading LLC",
            requested_amount=Decimal("250000"),
            currency="AED",
            loan_months=36,
            interest_rate=Decimal("8"),
        )
        session.add(case)
        session.commit()
        case_id = case.id

    response = api_client.post(f"/cases/{case_id}/documents", files={"file": ("statement.pdf", SAMPLE)})
    assert response.status_code == 202
    assert response.json()["status"] == "queued"

    health = api_client.get("/health")
    assert health.status_code == 200
    assert health.json()["queue"] == "unreachable"


# ---------- The real arq worker, in this process ----------


async def run_worker_once(ctx: dict, **extra) -> Worker:
    arq_worker = Worker(
        functions=[process_document, index_document],
        redis_settings=RedisSettings.from_dsn(os.environ["REDIS_URL"]),
        burst=True,
        handle_signals=False,
        keep_result=0,
        ctx=ctx,
        poll_delay=0.1,
        **extra,
    )
    try:
        await arq_worker.main()
    finally:
        await arq_worker.close()
    return arq_worker


def test_an_enqueued_document_is_read_by_a_real_arq_worker(test_redis):
    document_id = new_document()
    assert enqueue_document(document_id) is True

    ctx = {"settings": read_job_settings(), "reader": read_in_thread}
    arq_worker = asyncio.run(run_worker_once(ctx))
    # The reading job, then the index job it handed the document to (spec 05, R13).
    assert arq_worker.jobs_complete == 2
    assert arq_worker.jobs_failed == 0

    with Session(engine) as session:
        document = session.get(DocumentRow, document_id)
        assert document.status == "ready"
        assert document.page_count == len(extract_pages(SAMPLE))
        assert document.search_status == "indexed"
        assert document.chunk_count > 0
    # keep_result=0: Redis keeps no result, so the same job id can be queued again.
    assert test_redis.exists(f"arq:result:process-document:{document_id}") == 0


def test_the_sweep_puts_lost_documents_on_redis(test_redis):
    document_id = new_document()
    with engine.begin() as connection:
        statement = "UPDATE case_documents SET uploaded_at = now() - interval '31 seconds' WHERE id = :id"
        connection.execute(text(statement), {"id": document_id})

    async def sweep_twice():
        connection = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
        try:
            ctx = {"settings": read_job_settings(), "redis": connection}
            first = await sweep_documents(ctx)
            second = await sweep_documents(ctx)
        finally:
            await connection.aclose()
        return first, second

    first, second = asyncio.run(sweep_twice())
    assert first == 1
    # Still queued: the second sweep does not add a second job.
    assert second == 0
    assert test_redis.zrange("arq:queue", 0, -1) == [f"process-document:{document_id}".encode()]
