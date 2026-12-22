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

load_dotenv()

# The tests always use the mock language model, whatever .env says,
# so they never need Ollama or the network. Tests that need another mock mode
# replace get_provider (see test_explanations.py).
os.environ["LLM_PROVIDER"] = "mock"
os.environ["LLM_MOCK_MODE"] = "normal"

# The tests never use your Redis database (0). The few tests that need a real Redis
# use database 3; all other tests get the fake queue below.
redis_base = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
if redis_base.count("/") > 2:
    redis_base = redis_base.rsplit("/", 1)[0]
os.environ["REDIS_URL"] = f"{redis_base}/3"
# Fixed job settings, whatever .env says.
os.environ["JOB_TIMEOUT_SECONDS"] = "120"
os.environ["PROCESSING_DELAY_SECONDS"] = "0"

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


# A fixture is code that runs around a test. autouse=True runs it for every test,
# so each test starts with empty tables.
@pytest.fixture(autouse=True)
def empty_tables():
    from database.connection import engine

    # Never wipe anything but the test database.
    assert engine.url.database == "finsight_test"
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE credit_cases CASCADE"))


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
async def read_in_thread(content: bytes, pool) -> list[str]:
    from pdf.reader import extract_pages

    return await asyncio.to_thread(extract_pages, content)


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
