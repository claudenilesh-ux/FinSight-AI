"""Point the tests at their own database before any test imports database/connection.py."""

# Pytest loads this file automatically before it runs any test.

import asyncio
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import create_engine, make_url, text

from ai.breaker import reset_breakers
from observability import tracing

load_dotenv()

# The tests always use the mock language model, whatever .env says,
# so they never need Ollama or the network. Tests that need another mock mode
# replace get_provider (see test_explanations.py).
os.environ["LLM_PROVIDER"] = "mock"
os.environ["LLM_MOCK_MODE"] = "normal"
# The same for the embedding model (spec 05): always the mock, with fixed limits.
os.environ["EMBEDDING_PROVIDER"] = "mock"
os.environ["EMBED_TIMEOUT_SECONDS"] = "30"
# No reranker (spec 06b, R1), with fixed limits; set, never removed, so .env cannot
# switch one on. Tests of the reranker set RERANKER for themselves.
os.environ["RERANKER"] = "none"
os.environ["RERANKER_MODEL"] = ""
os.environ["RERANK_CANDIDATES"] = "20"
os.environ["RERANK_TIMEOUT_SECONDS"] = "10"
# The prompts always come from backend/ai/prompts/ (spec 09a, R12): an empty value is
# the default folder, and load_dotenv never refills a value that is set, even to "".
os.environ["LLM_PROMPTS_FOLDER"] = ""
# No backup model (spec 11a, R15): a backup from .env would answer for the model a test
# names. Set to empty, never removed, so load_dotenv cannot bring the .env value back.
os.environ["LLM_FALLBACK_PROVIDER"] = ""
# No answer cache and no case budget (spec 11b, R11): a test sees every real call.
# Tests of the cache and the budget turn them on for themselves.
os.environ["LLM_CACHE"] = "off"
os.environ["CASE_DAILY_TOKEN_BUDGET"] = ""
# No worker metrics page (spec 11c): test workers never bind port 9101.
os.environ["WORKER_METRICS_PORT"] = ""
# No traces sent (spec 11d); set to empty, never removed, so .env cannot switch them on.
os.environ["TRACING"] = ""
# OCR for scanned pages always on (spec 03a, R6), so .env cannot switch it off.
# Tests of OCR=off set it for themselves.
os.environ["OCR"] = "on"
# No saved analysis (spec 15a, R10): many tests change saved rows by hand.
# test_analysis_cache.py switches it on.
os.environ["ANALYSIS_CACHE"] = "off"
# No rate limits (spec 14a, R14): the tests send many requests from one address.
# Tests of the limits set them for themselves.
os.environ["RATE_LIMIT_PER_MINUTE"] = ""
os.environ["RATE_LIMIT_UPLOADS_PER_MINUTE"] = ""
os.environ["RATE_LIMIT_AI_PER_MINUTE"] = ""
os.environ["TRUSTED_PROXIES"] = ""

# The tests never use your Redis database (0). The few tests that need a real Redis
# use database 3; all other tests get the fake queue below.
redis_base = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
if redis_base.count("/") > 2:
    redis_base = redis_base.rsplit("/", 1)[0]
os.environ["REDIS_URL"] = f"{redis_base}/3"
# Fixed job settings, whatever .env says.
os.environ["JOB_TIMEOUT_SECONDS"] = "120"
os.environ["PROCESSING_DELAY_SECONDS"] = "0"
os.environ["INDEX_TIMEOUT_SECONDS"] = "600"

# Use the same database server, but a separate database called finsight_test.
# Your real cases are never touched by the tests.
dev_url = make_url(os.environ["DATABASE_URL"])
test_url = dev_url.set(database="finsight_test")
os.environ["DATABASE_URL"] = test_url.render_as_string(hide_password=False)

# CREATE DATABASE cannot run inside a transaction, hence AUTOCOMMIT.
with create_engine(dev_url, isolation_level="AUTOCOMMIT").connect() as connection:
    exists = connection.scalar(
        text("SELECT 1 FROM pg_database WHERE datname = 'finsight_test'")
    )
    if not exists:
        connection.execute(text("CREATE DATABASE finsight_test"))

# Building the test tables from the migrations tests the migrations too.
command.upgrade(Config(Path(__file__).parents[1] / "alembic.ini"), "head")


# Spec 11d: tracing is off at the start and end of every test; a test that wants spans
# calls tracing.use_memory_exporter() itself.
@pytest.fixture(autouse=True)
def tracing_off():
    tracing.stop_tracing()
    yield
    tracing.stop_tracing()


# Spec 11a: every test starts with no circuit breakers, so a breaker one test opened
# never sends another test's calls to a backup.
@pytest.fixture(autouse=True)
def fresh_breakers():
    reset_breakers()
    yield
    reset_breakers()


# A fixture is code that runs around a test. autouse=True runs it for every test,
# so each test starts with empty tables.
@pytest.fixture(autouse=True)
def empty_tables():
    from database.connection import engine

    # Never wipe anything but the test database.
    assert engine.url.database == "finsight_test"
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE credit_cases CASCADE"))
        empty_checkpoint_tables(connection)
        empty_eval_tables(connection)
        empty_audit_events(connection)


# LangGraph's checkpoint tables (spec 08b, R4) have no foreign key to credit_cases,
# so the TRUNCATE above does not reach them. checkpoint_migrations is kept: it says
# which library migrations have run. The migration tests downgrade below spec 08b,
# where the tables do not exist, so this checks first that they are there.
def empty_checkpoint_tables(connection) -> None:
    exists = connection.scalar(text("SELECT to_regclass('checkpoints')"))
    if exists is None:
        return
    connection.execute(text("TRUNCATE checkpoints, checkpoint_blobs, checkpoint_writes"))


# The eval history (spec 09a) has no foreign key to credit_cases either. The migration
# tests downgrade below spec 09a, where the tables do not exist, so check first.
def empty_eval_tables(connection) -> None:
    exists = connection.scalar(text("SELECT to_regclass('eval_runs')"))
    if exists is None:
        return
    connection.execute(text("TRUNCATE eval_runs CASCADE"))


# The audit log (spec 02b) has no foreign key to credit_cases, and its trigger refuses
# DELETE, so it is emptied with TRUNCATE (row triggers do not fire on it). The migration
# tests downgrade below spec 02b, where the table does not exist, so check first.
def empty_audit_events(connection) -> None:
    exists = connection.scalar(text("SELECT to_regclass('audit_events')"))
    if exists is None:
        return
    connection.execute(text("TRUNCATE audit_events"))


# Every test gets a fake queue instead of Redis (spec 04). It writes down the ids of
# the documents an upload queued: fake_queue.enqueued. Set fake_queue.reachable = False
# to act as if Redis were down. A test that needs the real queue removes the override.
@pytest.fixture(autouse=True)
def fake_queue():
    from jobs.queue import FakeQueue, get_queue
    from main import app

    queue = FakeQueue()

    def use_fake_queue() -> FakeQueue:
        return queue

    app.dependency_overrides[get_queue] = use_fake_queue
    yield queue
    app.dependency_overrides.pop(get_queue, None)


# Read the pages in a thread, the way the worker reads a short file. No process pool.
# Like the worker, it returns one PageRead per page (spec 10b, R2), and reads scanned
# pages by OCR when the OCR setting is on (spec 03a, R6).
async def read_in_thread(content: bytes, pool) -> list:
    from jobs.settings import read_job_settings
    from pdf.reader import read_document

    ocr_on = read_job_settings().ocr_on
    return await asyncio.to_thread(read_document, content, ocr_on=ocr_on)


# process_now(document_id) runs the background job at once, inside the test, and
# returns its result ("ready", "failed", "gone" or "skipped"). Route tests upload,
# call process_now, then read the pages or the analysis.
@pytest.fixture
def process_now():
    from jobs.documents import process_document
    from jobs.settings import read_job_settings

    def run_job(document_id) -> str:
        ctx = {"settings": read_job_settings(), "reader": read_in_thread}
        return asyncio.run(process_document(ctx, str(document_id)))

    return run_job


# index_now(document_id) runs the search index job at once, inside the test, with the
# mock embedding model, and returns its result ("indexed", "failed", "gone" or "skipped").
# There is no worker turn to take (no ctx["indexing"]), and the trace id is the job id
# the worker would use. Route tests upload, call process_now, then index_now.
@pytest.fixture
def index_now():
    from ai.providers import MockEmbedder
    from jobs.indexing import index_document
    from jobs.queue import index_job_id_for
    from jobs.settings import read_job_settings

    def run_job(document_id) -> str:
        ctx = {
            "settings": read_job_settings(),
            "embedder": MockEmbedder(),
            "job_id": index_job_id_for(document_id),
        }
        return asyncio.run(index_document(ctx, str(document_id)))

    return run_job
