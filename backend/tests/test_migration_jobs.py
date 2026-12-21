"""The spec 04 migration: old documents become "ready", and pages are deleted with their document."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head.
# This test steps back one revision, adds an "old" document, and upgrades again.

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database.connection import engine

# The revision before the background-jobs migration.
PREVIOUS_REVISION = "9c41d7be2a50"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")


# Add one case and one document the way the old schema stored them,
# with an upload time in the past so we can see it copied.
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
                "(id, case_id, filename, sha256, size_bytes, page_count, "
                "pages_without_text, content, uploaded_at) "
                "VALUES (:id, :case_id, 'old.pdf', :sha, 10, 1, '{}', 'x', "
                "'2026-01-02 03:04:05+00')"
            ),
            {"id": document_id, "case_id": case_id, "sha": "a" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO document_pages (document_id, page_number, text) "
                "VALUES (:id, 1, 'page one')"
            ),
            {"id": document_id},
        )
    return case_id, document_id


# Runs the test from the previous revision and always leaves the database at head,
# even when an assertion fails, so the other tests still find the newest tables.
@pytest.fixture
def old_document():
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    try:
        ids = insert_old_document()
        command.upgrade(ALEMBIC_CONFIG, "head")
        yield ids
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def test_old_document_becomes_ready(old_document):
    _, document_id = old_document
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT status, tries, error, processed_at, status_changed_at, uploaded_at "
                "FROM case_documents WHERE id = :id"
            ),
            {"id": document_id},
        ).one()

    assert row.status == "ready"
    assert row.tries == 0
    assert row.error is None
    assert row.processed_at is None
    # The old upload time was copied, not replaced by the time of the migration.
    assert row.status_changed_at == row.uploaded_at
    assert row.uploaded_at.year == 2026 and row.uploaded_at.month == 1


def test_page_count_is_nullable(old_document):
    _, document_id = old_document
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE case_documents SET page_count = NULL WHERE id = :id"),
            {"id": document_id},
        )
        page_count = connection.scalar(
            text("SELECT page_count FROM case_documents WHERE id = :id"),
            {"id": document_id},
        )
    assert page_count is None


@pytest.mark.parametrize("good_status", ["queued", "processing", "ready", "failed"])
def test_status_check_accepts_each_status(old_document, good_status):
    _, document_id = old_document
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE case_documents SET status = :status WHERE id = :id"),
            {"status": good_status, "id": document_id},
        )
        saved = connection.scalar(
            text("SELECT status FROM case_documents WHERE id = :id"), {"id": document_id}
        )
    assert saved == good_status


@pytest.mark.parametrize("bad_status", ["done", "READY", "", " ready"])
def test_status_check_rejects_a_bad_status(old_document, bad_status):
    _, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE case_documents SET status = :status WHERE id = :id"),
                {"status": bad_status, "id": document_id},
            )
    assert "ck_case_documents_status" in str(error.value)


def test_deleting_a_document_deletes_its_pages(old_document):
    _, document_id = old_document
    with engine.begin() as connection:
        # The setup really saved a page, so the count below means something.
        pages_before = connection.scalar(
            text("SELECT count(*) FROM document_pages WHERE document_id = :id"),
            {"id": document_id},
        )
        assert pages_before == 1

        connection.execute(
            text("DELETE FROM case_documents WHERE id = :id"), {"id": document_id}
        )
        pages_after = connection.scalar(
            text("SELECT count(*) FROM document_pages WHERE document_id = :id"),
            {"id": document_id},
        )
    assert pages_after == 0


def test_new_document_row_starts_queued():
    """The Python model gives a new upload "queued", unlike the database default."""
    from sqlalchemy.orm import Session

    from database.tables import CaseRow, DocumentRow

    with Session(engine) as session:
        case = CaseRow(company_name="New Company LLC", requested_amount=1000, currency="AED")
        session.add(case)
        session.flush()
        document = DocumentRow(
            case_id=case.id,
            filename="new.pdf",
            sha256="b" * 64,
            size_bytes=10,
            pages_without_text=[],
            content=b"x",
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        assert document.status == "queued"
        assert document.tries == 0
        assert document.page_count is None
        assert document.status_changed_at is not None
