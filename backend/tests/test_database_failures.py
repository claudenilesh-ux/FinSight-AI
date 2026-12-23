# What happens when the database fails (requested by Nilesh, 2026-12-23).
#
# Part 1: the database is down. Every endpoint answers 503 with a clear sentence.
# Part 2: the database stops in the middle of a save. Nothing is half saved, and the
#         same work succeeds afterwards.
#
# These tests never stop the real database. "Down" is an engine that points at a port
# where nothing listens. "Stops in the middle" ends only the one connection that is
# saving, after its rows were sent and before the commit: what a crash looks like to us.

import json
import logging
import threading
from contextlib import contextmanager
from uuid import uuid4

import pytest
from arq import Retry
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

import database.connection
import rag.ask
import routes.ask
from database.connection import DATABASE_DOWN, engine
from database.tables import AgentStepRow, CaseRow, DocumentRow, PageRow
from main import app
from test_agent_loop import case_a  # noqa: F401 (fixture)
from test_documents import SAMPLE, client, find_document, new_case, upload
from test_health import SECRET, engine_at
from test_review_job import memo_count, queued_review, review_now, run_row
from test_review_loop import clock  # noqa: F401 (fixture)

CASE = {
    "company_name": "Dubai Star Trading LLC",
    "requested_amount": "250000",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8",
}
ID = uuid4()


# ---------- Helpers ----------


# Point the API at a port where nothing listens.
@pytest.fixture
def database_down(monkeypatch):
    closed = engine_at("127.0.0.1", 1)
    monkeypatch.setattr(database.connection, "engine", closed)
    # These two files open their own sessions.
    monkeypatch.setattr(routes.ask, "engine", closed)
    monkeypatch.setattr(rag.ask, "engine", closed)


def is_a_case(row) -> bool:
    return isinstance(row, CaseRow)


def is_a_document(row) -> bool:
    return isinstance(row, DocumentRow)


# The sample has 3 pages. Failing on the last one also catches a save that is split in
# parts: the pages of an earlier part would still be there.
def is_the_last_page(row) -> bool:
    return isinstance(row, PageRow) and row.page_number == 3


def is_a_step(row) -> bool:
    return isinstance(row, AgentStepRow)


# While this runs, the first save that adds a row matching is_the_row loses its connection
# after the rows were sent and before the commit. Gives back a list that holds one
# entry once that happened, so a test can check that the failure was real.
@contextmanager
def connection_lost_while_saving(is_the_row, skip: int = 0):
    lost = []
    seen = []
    # The review saves from three threads at once, so only one may decide at a time.
    lock = threading.Lock()

    def end_the_connection(session, flush_context):
        with lock:
            end_if_it_is_the_one(session)

    def end_if_it_is_the_one(session):
        if lost:
            return
        has_row = False
        for row in session.new:
            if is_the_row(row):
                has_row = True
        if not has_row:
            return
        # Let the first "skip" saves through.
        if len(seen) < skip:
            seen.append(True)
            return
        process_id = session.scalar(text("SELECT pg_backend_pid()"))
        with engine.connect() as other:
            # Waits up to 5 seconds, until that connection has really ended.
            ended = other.scalar(text("SELECT pg_terminate_backend(:id, 5000)"), {"id": process_id})
        assert ended is True
        lost.append(process_id)

    event.listen(Session, "after_flush", end_the_connection)
    try:
        yield lost
    finally:
        event.remove(Session, "after_flush", end_the_connection)


def count_rows(table) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(table))


def assert_try_again(response) -> None:
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": DATABASE_DOWN}
    assert response.headers["retry-after"] == "60"


# ---------- Part 1: the database is down ----------


def test_the_message_says_to_try_again():
    assert "Please try again in a minute" in DATABASE_DOWN


@pytest.mark.parametrize(
    ("method", "path", "options"),
    [
        ("GET", "/cases", {}),
        ("POST", "/cases", {"json": CASE}),
        ("GET", f"/cases/{ID}", {}),
        ("GET", f"/cases/{ID}/analysis", {}),
        ("GET", f"/cases/{ID}/documents", {}),
        ("POST", f"/cases/{ID}/documents", {"files": {"file": ("a.pdf", SAMPLE)}}),
        ("DELETE", f"/cases/{ID}/documents/{ID}", {}),
        ("POST", f"/cases/{ID}/ask", {"json": {"question": "What is the revenue?"}}),
        ("POST", f"/cases/{ID}/agent-runs", {}),
        ("POST", f"/cases/{ID}/review-runs", {}),
    ],
)
def test_every_endpoint_says_try_again_when_the_database_is_down(
    database_down, caplog, method, path, options
):
    with caplog.at_level(logging.INFO):
        response = client.request(method, path, **options)
    assert_try_again(response)
    # Nothing about the server or the data, in the answer or in our log line.
    lines = []
    for record in caplog.records:
        if record.name == "routes.common":
            lines.append(record.getMessage())
    assert lines == [f"Database error during {method} {path}: OperationalError"]
    assert SECRET not in response.text


# The question's stream has already started, so the status stays 200 and the message
# comes as the "error" event.
def test_a_database_that_stops_during_a_question_says_try_again(monkeypatch):
    case_id = new_case()
    monkeypatch.setattr(rag.ask, "engine", engine_at("127.0.0.1", 1))
    response = client.post(f"/cases/{case_id}/ask", json={"question": "What is the revenue?"})
    assert response.status_code == 200
    last_event = response.text.strip().split("\n\n")[-1]
    name, data = last_event.split("\n")
    assert name == "event: error"
    assert json.loads(data.removeprefix("data: ")) == {"detail": DATABASE_DOWN}


def answer_when_the_session_raises(error: Exception):
    def broken_session():
        raise error

    app.dependency_overrides[database.connection.get_session] = broken_session
    try:
        # Without this option the test client raises the error instead of answering 500.
        return TestClient(app, raise_server_exceptions=False).get("/cases")
    finally:
        app.dependency_overrides.pop(database.connection.get_session)


def test_no_free_connection_says_try_again():
    assert_try_again(answer_when_the_session_raises(PoolTimeoutError("QueuePool limit")))


# Trying again does not help against a bug, so it must not get the "try again" message.
def test_a_wrong_query_is_still_a_server_error():
    error = ProgrammingError("SELECT", {}, Exception("no such column"))
    assert answer_when_the_session_raises(error).status_code == 500


# ---------- Part 2: the database stops during a save ----------


def test_an_upload_that_fails_saves_nothing_and_works_the_second_time(fake_queue):
    case_id = new_case()
    with connection_lost_while_saving(is_a_document) as lost:
        response = upload(case_id, SAMPLE)
    assert len(lost) == 1
    assert_try_again(response)
    assert count_rows(DocumentRow) == 0
    assert fake_queue.enqueued == []

    # The person does what the message says. The file is not "already attached".
    assert upload(case_id, SAMPLE).status_code == 202
    assert count_rows(DocumentRow) == 1


def test_a_new_case_that_fails_is_not_saved():
    with connection_lost_while_saving(is_a_case) as lost:
        response = client.post("/cases", json=CASE)
    assert len(lost) == 1
    assert_try_again(response)
    assert count_rows(CaseRow) == 0
    assert client.post("/cases", json=CASE).status_code == 201


# The worker saves all pages of a PDF in one transaction. It loses none of the
# document's three tries, because the file is not at fault.
def test_pages_that_fail_to_save_are_all_undone_and_saved_later(process_now):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    with connection_lost_while_saving(is_the_last_page) as lost:
        with pytest.raises(Retry):
            process_now(document_id)
    assert len(lost) == 1
    assert count_rows(PageRow) == 0
    document = find_document(case_id, document_id)
    assert document["status"] == "processing"
    assert document["tries"] == 0

    # The queue runs the job again: every page is there, once.
    assert process_now(document_id) == "ready"
    assert count_rows(PageRow) == 3


# A multi-agent review keeps the steps saved before the failure. Here the database is
# back at once: the agent whose save failed stops, so the run ends and makes no memo.
def test_a_review_keeps_its_earlier_steps_when_a_save_fails(case_a, clock):  # noqa: F811
    run_id = queued_review(case_a["case_id"])
    with connection_lost_while_saving(is_a_step, skip=4) as lost:
        assert review_now(run_id) == "agent_stopped"
    assert len(lost) == 1
    run = run_row(run_id)
    assert run.status == "stopped"
    assert run.stop_reason == "agent_stopped"
    # The saved rows and the run's own count agree: no step was half saved.
    assert count_rows(AgentStepRow) >= 4
    assert run.steps_used == count_rows(AgentStepRow)
    assert memo_count(run_id) == 0
