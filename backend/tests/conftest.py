"""Point the tests at their own database before any test imports database/connection.py."""

# Pytest loads this file automatically before it runs any test.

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
