# Case isolation for the search (spec 05, R19, hard rule 5): a search of one case never
# returns a chunk of another case, the database refuses a chunk filed under the wrong
# case, and a filtered HNSW search returns the right rows.
# Every test first checks that its setup worked (mistakes.md), so it can never pass
# only because nothing was found.

import random
from pathlib import Path
from uuid import UUID

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai.mock_embedding import DIMENSIONS, mock_vector
from ai.providers import MOCK_EMBEDDING_MODEL
from database.connection import engine
from database.tables import ChunkRow
from rag.search import VECTOR_SQL, vector_candidates
from test_documents import client, make_pdf, new_case, upload

SAMPLES = Path(__file__).parents[2] / "samples"
NOTES = (SAMPLES / "dubai-star-notes-2025.pdf").read_bytes()
TRADING = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()
COMPANY = "Dubai Star Trading LLC"
MODES = ("hybrid", "vector", "keyword")
QUESTIONS = [
    "Which bank provides the working capital facility?",
    "Who owns Star Logistics FZE?",
    "How much cash does the company hold?",
]
# A document only case B has. Its words are in no other sample.
ONLY_IN_B = make_pdf(
    f"{COMPANY}\nNotes to the financial statements\n"
    "Note 11. Marmalade exports\nThe company exports marmalade to Zanzibar."
)
ONLY_IN_B_QUESTION = "marmalade Zanzibar"


# Upload a file, read it and index it. Returns the document id.
def add_indexed(process_now, index_now, case_id, content: bytes, filename: str) -> str:
    response = upload(case_id, content, filename)
    assert response.status_code == 202, response.text
    document_id = response.json()["id"]
    assert process_now(document_id) == "ready"
    assert index_now(document_id) == "indexed"
    return document_id


def search(case_id, question: str, mode: str) -> dict:
    parameters = {"q": question, "mode": mode}
    response = client.get(f"/cases/{case_id}/search", params=parameters)
    assert response.status_code == 200, response.text
    return response.json()


def document_ids_of(answer: dict) -> set:
    found = set()
    for result in answer["results"]:
        found.add(result["document_id"])
    return found


# Two cases of the same company with the same two PDFs, and one more document in B.
@pytest.fixture
def two_cases(process_now, index_now):
    case_a = new_case(COMPANY)
    case_b = new_case(COMPANY)
    a_documents = {
        add_indexed(process_now, index_now, case_a, NOTES, "notes.pdf"),
        add_indexed(process_now, index_now, case_a, TRADING, "trading.pdf"),
    }
    b_documents = {
        add_indexed(process_now, index_now, case_b, NOTES, "notes.pdf"),
        add_indexed(process_now, index_now, case_b, TRADING, "trading.pdf"),
    }
    only_in_b = add_indexed(process_now, index_now, case_b, ONLY_IN_B, "marmalade.pdf")
    b_documents.add(only_in_b)
    return {
        "a": case_a,
        "b": case_b,
        "a_documents": a_documents,
        "b_documents": b_documents,
        "only_in_b": only_in_b,
    }


# Setup check (mistakes.md): both cases search documents, and in each case and mode
# at least one question finds something.
def assert_setup_worked(two_cases) -> None:
    for case_key, expected in (("a", 2), ("b", 3)):
        for mode in MODES:
            found_any = False
            for question in QUESTIONS:
                answer = search(two_cases[case_key], question, mode)
                assert answer["documents_searched"] == expected
                if len(answer["results"]) > 0:
                    found_any = True
            assert found_any, (case_key, mode)


# R19 (a): the same PDFs in two cases; each case only ever sees its own copies.
def test_each_case_returns_only_its_own_documents(two_cases):
    assert_setup_worked(two_cases)
    for mode in MODES:
        for question in QUESTIONS + [ONLY_IN_B_QUESTION]:
            answer_a = search(two_cases["a"], question, mode)
            assert document_ids_of(answer_a) <= two_cases["a_documents"], (question, mode)
            answer_b = search(two_cases["b"], question, mode)
            assert document_ids_of(answer_b) <= two_cases["b_documents"], (question, mode)


# R19 (b): a question whose only match is in B finds nothing of B when asked in A.
def test_a_question_that_matches_only_case_b_finds_nothing_of_b_in_a(two_cases):
    assert_setup_worked(two_cases)
    # Setup check: in B the question really finds B's own document first.
    answer_b = search(two_cases["b"], ONLY_IN_B_QUESTION, "keyword")
    assert answer_b["results"][0]["document_id"] == two_cases["only_in_b"]

    for mode in MODES:
        answer_a = search(two_cases["a"], ONLY_IN_B_QUESTION, mode)
        found = document_ids_of(answer_a)
        assert two_cases["only_in_b"] not in found
        assert found.isdisjoint(two_cases["b_documents"])
    # Keyword search in A finds nothing at all: no word is shared.
    assert search(two_cases["a"], ONLY_IN_B_QUESTION, "keyword")["results"] == []


# R19 (c): the database refuses a chunk whose case differs from its document's case.
def test_the_database_refuses_a_chunk_of_another_case(two_cases):
    with Session(engine) as session:
        chunk = ChunkRow(
            document_id=UUID(two_cases["only_in_b"]),
            case_id=UUID(two_cases["a"]),
            page_number=1,
            chunk_index=99,
            section=None,
            text="A chunk filed under the wrong case.",
            embedding=mock_vector("wrong case"),
            embedding_model=MOCK_EMBEDDING_MODEL,
        )
        session.add(chunk)
        with pytest.raises(IntegrityError) as error:
            session.commit()
    assert "fk_chunks_document_case" in str(error.value)


# ---------- R19 (d): a filtered HNSW search returns the right rows ----------

HNSW_QUESTION = "Which bank provides the working capital facility?"
FILLER_WORDS = [
    "amber", "basalt", "cedar", "dune", "ember", "fjord", "granite", "harbour",
    "indigo", "jasper", "kelp", "lagoon", "marble", "nectar", "onyx", "pebble",
]
A_TEXTS = [
    "Going concern: directors expect trading to continue.",
    "Inventory is counted at each year end.",
    "Rent is paid quarterly in advance.",
]


# A ready document with no chunks of its own (it is never indexed by the job).
def ready_document(process_now, case_id, content: bytes, filename: str) -> str:
    response = upload(case_id, content, filename)
    assert response.status_code == 202, response.text
    document_id = response.json()["id"]
    assert process_now(document_id) == "ready"
    return document_id


def add_chunk(session: Session, document_id: str, case_id: str, index: int, chunk_text: str) -> None:
    chunk = ChunkRow(
        document_id=UUID(document_id),
        case_id=UUID(case_id),
        page_number=1,
        chunk_index=index,
        section=None,
        text=chunk_text,
        embedding=mock_vector(chunk_text),
        embedding_model=MOCK_EMBEDDING_MODEL,
    )
    session.add(chunk)


# Case B: 300 chunks that all hold the question's words (plus 6 random filler words
# from a fixed seed). Case A: 3 chunks that share no word with the question.
# So without the case filter, the nearest rows are all B's.
@pytest.fixture
def hnsw_cases(process_now):
    case_a = new_case(COMPANY)
    case_b = new_case(COMPANY)
    document_a = ready_document(process_now, case_a, make_pdf(f"{COMPANY} A"), "a.pdf")
    document_b = ready_document(process_now, case_b, make_pdf(f"{COMPANY} B"), "b.pdf")
    picker = random.Random(17)
    with Session(engine) as session:
        for index in range(300):
            filler = " ".join(picker.choices(FILLER_WORDS, k=6))
            chunk_text = f"The bank provides a working capital facility, line {index}. {filler}"
            add_chunk(session, document_b, case_b, index, chunk_text)
        for index in range(3):
            add_chunk(session, document_a, case_a, index, A_TEXTS[index])
        session.commit()
    return {"a": case_a, "b": case_b, "document_a": document_a, "document_b": document_b}


def index_exists(session: Session, name: str) -> bool:
    found = session.scalar(
        text("SELECT count(*) FROM pg_indexes WHERE tablename = 'chunks' AND indexname = :name"),
        {"name": name},
    )
    return found == 1


def test_filtered_hnsw_search_returns_the_right_rows(hnsw_cases):
    vector = mock_vector(HNSW_QUESTION)
    case_a = UUID(hnsw_cases["a"])
    document_a = UUID(hnsw_cases["document_a"])
    a_parameters = {
        "vector": vector,
        "case_id": case_a,
        "model": MOCK_EMBEDDING_MODEL,
        "document_ids": [document_a],
        "limit": 3,
    }

    with Session(engine) as session:
        # Without these two indexes the planner cannot sort A's few rows from a btree,
        # and with sequential scans off it must use the HNSW index.
        session.execute(text("DROP INDEX ix_chunks_case_model"))
        session.execute(text("ALTER TABLE chunks DROP CONSTRAINT uq_chunks_document_index"))
        session.execute(text("SET LOCAL enable_seqscan = off"))

        # Positive case: the plan uses HNSW, and the real vector half (with its own
        # SET LOCALs: strict_order, ef_search 100) returns A's 3 chunks, even when the
        # transaction had the bad settings before.
        # The same SQL as the search, with the vector bound as a pgvector value.
        explain = text("EXPLAIN " + VECTOR_SQL.text).bindparams(
            bindparam("vector", type_=Vector(DIMENSIONS))
        )
        plan_rows = session.execute(explain, a_parameters)
        plan = ""
        for row in plan_rows:
            plan = plan + row[0] + "\n"
        assert "Index Scan using ix_chunks_embedding_hnsw" in plan, plan
        # The bad settings first, so the test fails if vector_candidates ever stops
        # setting strict_order and ef_search 100 itself (pgvector 1.0.0 already
        # defaults to strict_order, which would hide a missing SET LOCAL).
        session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
        session.execute(text("SET LOCAL hnsw.ef_search = 10"))
        candidates = vector_candidates(
            session, case_a, MOCK_EMBEDDING_MODEL, [document_a], vector, 3
        )
        found_texts = set()
        for candidate in candidates:
            assert candidate.document_id == document_a
            found_texts.add(session.get(ChunkRow, candidate.chunk_id).text)
        assert found_texts == set(A_TEXTS)
        # With strict_order even ef_search 10 finds the rows, so the setting itself is
        # checked too: vector_candidates must have set both.
        assert session.scalar(text("SHOW hnsw.iterative_scan")) == "strict_order"
        assert session.scalar(text("SHOW hnsw.ef_search")) == "100"

        # Negative case: without the iterative scan and with a small ef_search, the
        # same filtered query loses rows. It proves the iterative scan is what keeps
        # a filtered search complete.
        session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
        session.execute(text("SET LOCAL hnsw.ef_search = 10"))
        # Setup check: without the case filter, the first 10 rows are all case B's.
        unfiltered = session.execute(
            text(
                "SELECT c.case_id FROM chunks c "
                "ORDER BY c.embedding <=> CAST(:vector AS vector) LIMIT 10"
            ),
            {"vector": str(vector)},
        ).all()
        assert len(unfiltered) == 10
        for row in unfiltered:
            assert str(row.case_id) == hnsw_cases["b"]
        filtered = session.execute(VECTOR_SQL, a_parameters).all()
        assert len(filtered) < 3

        session.rollback()

    # After the rollback both indexes exist again.
    with Session(engine) as session:
        assert index_exists(session, "ix_chunks_case_model")
        assert index_exists(session, "uq_chunks_document_index")
        assert index_exists(session, "ix_chunks_embedding_hnsw")
