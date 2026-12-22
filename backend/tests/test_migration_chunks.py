"""The spec 05 migration: the chunks table, the search columns and their rules."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head.
# The fixture steps back to the revision before spec 05, adds an "old" document,
# and upgrades again, so we see what the migration does to rows that already exist.

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, DataError
from sqlalchemy.orm import Session

from database.connection import engine
from database.tables import EMBEDDING_DIMENSIONS, CaseRow, ChunkRow, DocumentRow

# The revision before the chunks migration (spec 04, background jobs).
PREVIOUS_REVISION = "b7e2d4a91c3f"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")


# A valid embedding: 768 numbers, written the way pgvector reads them ("[1,0,0,...]").
def vector_text() -> str:
    numbers = ["0"] * EMBEDDING_DIMENSIONS
    numbers[0] = "1"
    return "[" + ",".join(numbers) + "]"


def insert_case(connection, company_name: str) -> object:
    case_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO credit_cases (id, company_name, requested_amount, currency, status) "
            "VALUES (:id, :name, 1000, 'AED', 'draft')"
        ),
        {"id": case_id, "name": company_name},
    )
    return case_id


# A document the way the spec 04 schema stored it, uploaded in the past.
def insert_document(connection, case_id, sha_letter: str) -> object:
    document_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO case_documents "
            "(id, case_id, filename, sha256, size_bytes, page_count, "
            "pages_without_text, content, uploaded_at) "
            "VALUES (:id, :case_id, 'old.pdf', :sha, 10, 1, '{}', 'x', "
            "'2026-01-02 03:04:05+00')"
        ),
        {"id": document_id, "case_id": case_id, "sha": sha_letter * 64},
    )
    return document_id


# Insert one chunk with plain SQL. Returns nothing; a broken rule raises.
def insert_chunk(
    connection,
    document_id,
    case_id,
    chunk_index: int = 0,
    page_number: int = 1,
    chunk_text: str = "The bank provides a working capital facility.",
    section: str | None = "Note 5. Bank facilities and covenants",
    vector: str | None = None,
) -> None:
    if vector is None:
        vector = vector_text()
    connection.execute(
        text(
            "INSERT INTO chunks (id, document_id, case_id, page_number, chunk_index, "
            "section, text, embedding, embedding_model) "
            "VALUES (:id, :document_id, :case_id, :page_number, :chunk_index, "
            ":section, :text, CAST(:vector AS vector), 'mock-hash-v1')"
        ),
        {
            "id": uuid4(),
            "document_id": document_id,
            "case_id": case_id,
            "page_number": page_number,
            "chunk_index": chunk_index,
            "section": section,
            "text": chunk_text,
            "vector": vector,
        },
    )


def count_chunks(connection, document_id) -> int:
    return connection.scalar(
        text("SELECT count(*) FROM chunks WHERE document_id = :id"), {"id": document_id}
    )


# Runs the test from the previous revision and always leaves the database at head,
# even when an assertion fails, so the other tests still find the newest tables.
@pytest.fixture
def old_document():
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    try:
        with engine.begin() as connection:
            case_id = insert_case(connection, "Old Company LLC")
            document_id = insert_document(connection, case_id, "a")
        command.upgrade(ALEMBIC_CONFIG, "head")
        yield case_id, document_id
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def test_old_document_starts_waiting(old_document):
    _, document_id = old_document
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT search_status, search_tries, search_error, search_model, "
                "chunk_count, indexed_at, search_status_changed_at, uploaded_at "
                "FROM case_documents WHERE id = :id"
            ),
            {"id": document_id},
        ).one()

    assert row.search_status == "waiting"
    assert row.search_tries == 0
    assert row.search_error is None
    assert row.search_model is None
    assert row.chunk_count is None
    assert row.indexed_at is None
    # The old upload time was copied, so the first sweep sees an old "waiting" row.
    assert row.search_status_changed_at == row.uploaded_at
    assert row.uploaded_at.year == 2026 and row.uploaded_at.month == 1


@pytest.mark.parametrize("good_status", ["waiting", "indexing", "indexed", "failed"])
def test_search_status_check_accepts_each_status(old_document, good_status):
    _, document_id = old_document
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE case_documents SET search_status = :status WHERE id = :id"),
            {"status": good_status, "id": document_id},
        )
        saved = connection.scalar(
            text("SELECT search_status FROM case_documents WHERE id = :id"),
            {"id": document_id},
        )
    assert saved == good_status


@pytest.mark.parametrize("bad_status", ["ready", "INDEXED", "", " waiting"])
def test_search_status_check_rejects_a_bad_status(old_document, bad_status):
    _, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE case_documents SET search_status = :status WHERE id = :id"),
                {"status": bad_status, "id": document_id},
            )
    assert "ck_case_documents_search_status" in str(error.value)


def test_chunk_of_an_old_document_is_saved_with_its_words(old_document):
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id)
        row = connection.execute(
            text(
                "SELECT search_vector::text AS words, created_at "
                "FROM chunks WHERE document_id = :id"
            ),
            {"id": document_id},
        ).one()

    # PostgreSQL filled the keyword column by itself, with stemmed words:
    # a word of the section has weight A, a word of the text weight B,
    # and "bank" is in both (positions 3 and 8).
    assert "'coven':6A" in row.words
    assert "'capit':12B" in row.words
    assert "'bank':3A,8B" in row.words
    assert row.created_at is not None


def test_keyword_search_finds_the_chunk(old_document):
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id)
        found = connection.scalar(
            text(
                "SELECT count(*) FROM chunks "
                "WHERE search_vector @@ to_tsquery('english', 'covenants')"
            )
        )
    assert found == 1


def test_chunk_with_another_cases_id_is_refused(old_document):
    """Hard rule 5: the composite foreign key ties a chunk to its document's case."""
    _, document_id = old_document
    with engine.begin() as connection:
        other_case_id = insert_case(connection, "Other Company LLC")

    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, other_case_id)
    assert "fk_chunks_document_case" in str(error.value)


def test_deleting_a_document_deletes_its_chunks(old_document):
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id, chunk_index=0)
        insert_chunk(connection, document_id, case_id, chunk_index=1)
        # The setup really saved two chunks, so the count after the delete means something.
        assert count_chunks(connection, document_id) == 2

        connection.execute(
            text("DELETE FROM case_documents WHERE id = :id"), {"id": document_id}
        )
        assert count_chunks(connection, document_id) == 0


def test_the_same_chunk_index_twice_is_refused(old_document):
    case_id, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, case_id, chunk_index=3)
            insert_chunk(connection, document_id, case_id, chunk_index=3)
    assert "uq_chunks_document_index" in str(error.value)


@pytest.mark.parametrize("length", [1, 1000])
def test_chunk_text_length_at_the_limits_is_accepted(old_document, length):
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id, chunk_text="x" * length)
        assert count_chunks(connection, document_id) == 1


@pytest.mark.parametrize("length", [0, 1001])
def test_chunk_text_length_over_the_limits_is_refused(old_document, length):
    case_id, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, case_id, chunk_text="x" * length)
    assert "ck_chunks_text_length" in str(error.value)


def test_page_number_zero_is_refused(old_document):
    case_id, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, case_id, page_number=0)
    assert "ck_chunks_page_number" in str(error.value)


def test_negative_chunk_index_is_refused(old_document):
    case_id, document_id = old_document
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, case_id, chunk_index=-1)
    assert "ck_chunks_chunk_index" in str(error.value)


@pytest.mark.parametrize("size", [767, 769])
def test_vector_of_the_wrong_size_is_refused(old_document, size):
    case_id, document_id = old_document
    wrong_vector = "[" + ",".join(["1"] * size) + "]"
    with pytest.raises(DataError) as error:
        with engine.begin() as connection:
            insert_chunk(connection, document_id, case_id, vector=wrong_vector)
    assert "768" in str(error.value)


def test_section_may_be_empty(old_document):
    """Text before a page's first heading has no section."""
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id, section=None)
        assert count_chunks(connection, document_id) == 1


def test_downgrade_removes_the_table_and_columns_but_keeps_the_extension(old_document):
    case_id, document_id = old_document
    with engine.begin() as connection:
        insert_chunk(connection, document_id, case_id)

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    with engine.connect() as connection:
        inspector = inspect(connection)
        tables = inspector.get_table_names()
        columns = []
        for column in inspector.get_columns("case_documents"):
            columns.append(column["name"])
        unique_names = []
        for constraint in inspector.get_unique_constraints("case_documents"):
            unique_names.append(constraint["name"])
        extension = connection.scalar(
            text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
        )
        documents_left = connection.scalar(
            text("SELECT count(*) FROM case_documents WHERE id = :id"), {"id": document_id}
        )

    assert "chunks" not in tables
    for name in [
        "search_status",
        "search_error",
        "search_tries",
        "search_status_changed_at",
        "search_model",
        "chunk_count",
        "indexed_at",
    ]:
        assert name not in columns
    assert "uq_case_documents_id_case" not in unique_names
    assert extension == "vector"
    # The document itself is kept.
    assert documents_left == 1

    # Upgrading again works on a database where the extension already exists.
    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.connect() as connection:
        inspector = inspect(connection)
        assert "chunks" in inspector.get_table_names()
        status = connection.scalar(
            text("SELECT search_status FROM case_documents WHERE id = :id"),
            {"id": document_id},
        )
    assert status == "waiting"


def test_indexes_are_built_as_in_the_spec():
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'chunks'")
        ).all()
    definitions = {}
    for row in rows:
        definitions[row.indexname] = row.indexdef

    hnsw = definitions["ix_chunks_embedding_hnsw"]
    assert "USING hnsw (embedding vector_cosine_ops)" in hnsw
    assert "m='16'" in hnsw and "ef_construction='64'" in hnsw
    assert "USING gin (search_vector)" in definitions["ix_chunks_search_vector"]
    assert "btree (case_id, embedding_model)" in definitions["ix_chunks_case_model"]
    assert "UNIQUE" in definitions["uq_chunks_document_index"]


def test_new_document_and_chunk_through_the_python_model():
    """The Python tables match the migration: a new upload starts "waiting",
    and a chunk saved through ChunkRow is loaded back through document.chunks."""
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
        session.flush()

        vector = [0.0] * EMBEDDING_DIMENSIONS
        vector[1] = 1.0
        chunk = ChunkRow(
            document_id=document.id,
            case_id=case.id,
            page_number=2,
            chunk_index=0,
            section=None,
            text="Going concern: directors expect trading to continue.",
            embedding=vector,
            embedding_model="mock-hash-v1",
        )
        session.add(chunk)
        session.commit()
        session.refresh(document)

        assert document.search_status == "waiting"
        assert document.search_tries == 0
        assert document.search_status_changed_at is not None
        assert document.chunk_count is None
        assert len(document.chunks) == 1
        saved = document.chunks[0]
        assert saved.page_number == 2
        assert len(saved.embedding) == EMBEDDING_DIMENSIONS
        assert saved.embedding[1] == 1.0
        assert saved.search_vector is not None
