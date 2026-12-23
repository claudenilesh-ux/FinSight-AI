# What happens when the database freezes: it keeps its connections but answers nothing.
#
# The tests never freeze the real database. They put a small "gate" between the app and
# the database: a program that passes every byte on, until a test closes it. From then on
# bytes still go in, but nothing comes out: what a frozen database looks like to us.

import asyncio
import socket
import threading
import time
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import database.connection
import worker
from database.connection import API_QUERY_SECONDS, STILL_WORKING, engine, new_engine
from database.limited_connection import EXTRA_WAIT_SECONDS, connect_with_limit
from database.tables import DocumentRow
from jobs.time_limits import DATABASE_WORK_SECONDS
from test_database_failures import assert_try_again, count_rows
from test_documents import SAMPLE, client, new_case, upload
from test_migration_resume import psycopg_url

# The limit the tests use, so that they are quick.
TEST_SECONDS = 1
# After this long the app must have given up: the limit, the extra wait, 3 seconds to
# try a new connection, and some room for a slow computer.
MOST_SECONDS = TEST_SECONDS + EXTRA_WAIT_SECONDS + 3 + 4


class Gate:
    """Passes bytes between the app and the database until it is frozen."""

    def __init__(self) -> None:
        self.frozen = False
        self.sockets = []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.accept_connections, daemon=True).start()

    def accept_connections(self) -> None:
        while True:
            try:
                app_side, _ = self.server.accept()
            except OSError:
                # The test is over.
                return
            database_side = socket.create_connection((engine.url.host, engine.url.port))
            self.sockets.extend([app_side, database_side])
            for source, target in [(app_side, database_side), (database_side, app_side)]:
                threading.Thread(target=self.pass_on, args=(source, target), daemon=True).start()

    def pass_on(self, source: socket.socket, target: socket.socket) -> None:
        try:
            while True:
                data = source.recv(65536)
                if data == b"":
                    # One side closed the connection, so close the other side too.
                    target.shutdown(socket.SHUT_RDWR)
                    return
                if not self.frozen:
                    target.sendall(data)
        except OSError:
            return

    def close(self) -> None:
        self.server.close()
        for one in self.sockets:
            one.close()


@pytest.fixture
def gate():
    gate = Gate()
    yield gate
    gate.close()


# The API's engine, but through the gate and with a short limit.
@pytest.fixture
def gated_engine(gate, monkeypatch):
    monkeypatch.setattr(database.connection, "query_seconds", TEST_SECONDS)
    gated = new_engine(engine.url.set(host="127.0.0.1", port=gate.port))
    monkeypatch.setattr(database.connection, "engine", gated)
    yield gated
    gated.dispose()


# ---------- A frozen database ----------


# The first request leaves an open connection in the pool. That is the case that used to
# wait for ever: connect_timeout only helps for a new connection.
def test_a_frozen_database_says_try_again_instead_of_waiting(gate, gated_engine):
    assert client.get("/cases").status_code == 200
    gate.frozen = True
    started = time.monotonic()
    assert_try_again(client.get("/cases"))
    assert time.monotonic() - started < MOST_SECONDS

    # The database works again: so does the app, without a restart.
    gate.frozen = False
    assert client.get("/cases").status_code == 200


# The database freezes after the file was sent and before the save is confirmed.
def test_an_upload_into_a_frozen_database_saves_nothing(gate, gated_engine):
    case_id = new_case()

    def freeze(session, flush_context):
        for row in session.new:
            if isinstance(row, DocumentRow):
                gate.frozen = True

    event.listen(Session, "after_flush", freeze)
    try:
        started = time.monotonic()
        response = upload(case_id, SAMPLE)
        waited = time.monotonic() - started
    finally:
        event.remove(Session, "after_flush", freeze)
    assert gate.frozen is True
    assert_try_again(response)
    assert waited < MOST_SECONDS

    gate.frozen = False
    assert count_rows(DocumentRow) == 0
    assert upload(case_id, SAMPLE).status_code == 202


# A late answer must never be taken for the answer to the next question.
def test_a_connection_that_got_no_answer_is_closed(gate):
    url = engine.url.set(drivername="postgresql", host="127.0.0.1", port=gate.port)
    connection = connect_with_limit(TEST_SECONDS, url.render_as_string(hide_password=False))
    gate.frozen = True
    with pytest.raises(psycopg.OperationalError, match="did not answer in time"):
        connection.execute("SELECT 1")
    assert connection.closed


# ---------- A slow query in a database that works ----------


# The database stops the query itself, so the connection stays open and can be used again.
def test_a_slow_query_is_stopped_by_the_database(monkeypatch):
    monkeypatch.setattr(database.connection, "query_seconds", TEST_SECONDS)
    limited = new_engine(engine.url)
    with limited.connect() as connection:
        process_id = connection.scalar(text("SELECT pg_backend_pid()"))
        with pytest.raises(OperationalError, match="statement timeout"):
            connection.execute(text("SELECT pg_sleep(30)"))
        connection.rollback()
        assert connection.scalar(text("SELECT pg_backend_pid()")) == process_id
    limited.dispose()


# The worker holds the document's row while it saves a big file. The database works, so
# the person must not read that it is down.
def test_a_file_that_is_being_saved_has_its_own_message(monkeypatch):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    monkeypatch.setattr(database.connection, "query_seconds", TEST_SECONDS)
    limited = new_engine(engine.url)
    monkeypatch.setattr(database.connection, "engine", limited)
    with Session(engine) as saving:
        saving.get(DocumentRow, UUID(document_id), with_for_update=True)
        response = client.delete(f"/cases/{case_id}/documents/{document_id}")
    limited.dispose()
    assert response.status_code == 503
    assert response.json() == {"detail": STILL_WORKING}
    assert count_rows(DocumentRow) == 1
    # The save is over: now the delete works.
    monkeypatch.undo()
    assert client.delete(f"/cases/{case_id}/documents/{document_id}").status_code == 204


# ---------- The limits ----------


def test_options_in_the_address_are_kept():
    connection = connect_with_limit(
        TEST_SECONDS, psycopg_url(), options="-c application_name=kept -c statement_timeout=99"
    )
    with connection:
        assert connection.execute("SHOW application_name").fetchone() == ("kept",)
        assert connection.execute("SHOW statement_timeout").fetchone() == ("1s",)
        assert connection.execute("SHOW lock_timeout").fetchone() == ("800ms",)


# The API gives up before the worker does: a person waits for it.
def test_the_worker_waits_longer_than_the_api(monkeypatch):
    # monkeypatch puts the API's limit back after the test.
    monkeypatch.setattr(database.connection, "query_seconds", API_QUERY_SECONDS)

    def do_nothing():
        pass

    async def stop_here():
        raise RuntimeError("far enough")

    monkeypatch.setattr(worker, "start_first_pool", stop_here)
    # The real ones change the shared "jobs" and "ai" loggers, which other tests check.
    monkeypatch.setattr(worker, "set_up_job_logging", do_nothing)
    monkeypatch.setattr(worker, "set_up_ai_logging", do_nothing)
    with pytest.raises(RuntimeError, match="far enough"):
        asyncio.run(worker.startup({}))
    assert database.connection.query_seconds == DATABASE_WORK_SECONDS
    assert API_QUERY_SECONDS < DATABASE_WORK_SECONDS
