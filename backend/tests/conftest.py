"""Point the tests at their own database before any test imports db.py."""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import create_engine, make_url, text

load_dotenv()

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


@pytest.fixture(autouse=True)
def empty_tables():
    from db import engine

    # Never wipe anything but the test database.
    assert engine.url.database == "finsight_test"
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE credit_cases CASCADE"))
