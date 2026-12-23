"""The spec 10b migration: documents.pages_with_hidden_text (R4)."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head.
# These tests go down one revision and up again through Alembic, never by hand
# (mistakes.md). If the test database reports the 1600-column limit, rebuild it
# with `alembic downgrade base` (mistakes.md).

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from database.connection import engine

# The revision before this migration (spec 09a, eval runs).
PREVIOUS_REVISION = "e3a9b6c1d204"
THIS_REVISION = "a7c3e9f1b250"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")


# The columns of case_documents, by name.
def document_columns() -> dict:
    with engine.connect() as connection:
        columns = {}
        for column in inspect(connection).get_columns("case_documents"):
            columns[column["name"]] = column
        return columns


# Add one case and one document the way the schema before this migration stored them.
def insert_old_document() -> tuple:
    case_id = uuid4()
    document_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO credit_cases (id, company_name, requested_amount, currency, status) "
                "VALUES (:id, 'Old Company LLC', 1000, 'AED', 'draft')"
            ),
            {"id": case_id},
        )
        connection.execute(
            text(
                "INSERT INTO case_documents "
                "(id, case_id, filename, sha256, size_bytes, page_count, pages_without_text, content) "
                "VALUES (:id, :case_id, 'old.pdf', :sha, 10, 1, '{}', 'x')"
            ),
            {"id": document_id, "case_id": case_id, "sha": "b" * 64},
        )
    return case_id, document_id


# Steps back to the previous revision for the test, and always leaves the
# database at head, even when an assertion fails.
@pytest.fixture
def at_previous_revision():
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def test_the_column_exists_at_head_with_its_default():
    columns = document_columns()
    assert "pages_with_hidden_text" in columns
    column = columns["pages_with_hidden_text"]
    assert column["nullable"] is False
    assert "{}" in str(column["default"])


def test_downgrade_removes_the_column_and_upgrade_adds_it_back(at_previous_revision):
    assert "pages_with_hidden_text" not in document_columns()

    command.upgrade(ALEMBIC_CONFIG, THIS_REVISION)
    assert "pages_with_hidden_text" in document_columns()

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    assert "pages_with_hidden_text" not in document_columns()

    command.upgrade(ALEMBIC_CONFIG, THIS_REVISION)
    assert "pages_with_hidden_text" in document_columns()


def test_an_old_document_gets_an_empty_list(at_previous_revision):
    _, document_id = insert_old_document()
    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.connect() as connection:
        pages = connection.scalar(
            text("SELECT pages_with_hidden_text FROM case_documents WHERE id = :id"),
            {"id": document_id},
        )
    assert pages == []


def test_the_column_refuses_null():
    case_id, document_id = uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO credit_cases (id, company_name, requested_amount, currency, status) "
                "VALUES (:id, 'New Company LLC', 1000, 'AED', 'draft')"
            ),
            {"id": case_id},
        )
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO case_documents "
                    "(id, case_id, filename, sha256, size_bytes, pages_without_text, "
                    "pages_with_hidden_text, content) "
                    "VALUES (:id, :case_id, 'new.pdf', :sha, 10, '{}', NULL, 'x')"
                ),
                {"id": document_id, "case_id": case_id, "sha": "c" * 64},
            )
    assert "pages_with_hidden_text" in str(error.value)
