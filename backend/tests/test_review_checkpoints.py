"""The guarded checkpointer of the review (spec 08b, R4 and R5).

GuardedSaver only reads and writes its own run's thread, renews the run's lease in the
same transaction as every write, refuses every library method the review does not use,
and stores error objects by their type only."""

import asyncio
import operator
from http import HTTPStatus
from typing import Annotated, TypedDict
from uuid import uuid4

import langgraph._internal._constants
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from psycopg.rows import dict_row
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

import database.connection
from agents.review_checkpoints import (
    ALLOWED_SAVER_METHODS,
    LANGGRAPH_ERROR_CHANNEL,
    REFUSED_SAVER_METHODS,
    CheckpointMethodRefused,
    CheckpointSetupRefused,
    GuardedSaver,
    WrongThread,
    checkpoint_url,
    delete_checkpoints,
    delete_orphan_checkpoints,
    open_checkpointer,
)
from agents.review_store import Lease, LeaseLost
from database.connection import engine
from database.tables import PageRow
from test_agent_loop import case_a  # noqa: F401 (fixture)
from test_review_lease import (
    LEASE_SECONDS,
    change_token,
    leased_run,
    lease_until_of,
    new_case,
    stop_run,
)

CHECKPOINT_DATA_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")

# ---------- Helpers ----------


class Killed(BaseException):
    """Stands for a killed worker: not caught by "except Exception"."""


# A connection that records every use and never reaches a database.
class FakeConnection:
    def __init__(self):
        self.uses = []

    def cursor(self, *args, **kwargs):
        self.uses.append("cursor")
        raise AssertionError("cursor used")

    def execute(self, *args, **kwargs):
        self.uses.append("execute")
        raise AssertionError("execute used")

    def pipeline(self, *args, **kwargs):
        self.uses.append("pipeline")
        raise AssertionError("pipeline used")

    def transaction(self, *args, **kwargs):
        self.uses.append("transaction")
        raise AssertionError("transaction used")


def fake_saver():
    lease = Lease(run_id=uuid4(), token=uuid4(), seconds=LEASE_SECONDS)
    connection = FakeConnection()
    return GuardedSaver(connection, lease), connection, lease


def config_of(run_id) -> dict:
    return {"configurable": {"thread_id": str(run_id), "checkpoint_ns": ""}}


@pytest.fixture
def leased():
    run_id, token = leased_run(new_case())
    return Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)


def rows_of(table: str, run_id) -> int:
    with Session(engine) as session:
        return session.scalar(
            text(f"SELECT count(*) FROM {table} WHERE thread_id = :t"), {"t": str(run_id)}
        )


def all_rows(run_id) -> tuple[int, int, int]:
    counts = []
    for table in CHECKPOINT_DATA_TABLES:
        counts.append(rows_of(table, run_id))
    return tuple(counts)


# A plain checkpoint put through the saver; returns the config with its checkpoint id.
def put_one(saver: GuardedSaver, run_id) -> dict:
    metadata = {"source": "input", "step": -1, "parents": {}}
    return saver.put(config_of(run_id), empty_checkpoint(), metadata, {})


class CountState(TypedDict):
    visits: Annotated[list, operator.add]


# A one-node graph: "work" adds one visit, or does what "action" says.
def one_node_graph(saver, action=None):
    def work(state: CountState) -> dict:
        if action is not None:
            action()
        return {"visits": ["work"]}

    builder = StateGraph(CountState)
    builder.add_node("work", work)
    builder.add_edge(START, "work")
    builder.add_edge("work", END)
    return builder.compile(checkpointer=saver)


# ---------- Constants and the library's surface ----------


def test_the_error_channel_is_langgraphs():
    assert LANGGRAPH_ERROR_CHANNEL == langgraph._internal._constants.ERROR


def test_setup_is_refused():
    saver, connection, _lease = fake_saver()
    with pytest.raises(CheckpointSetupRefused):
        saver.setup()
    assert connection.uses == []


def test_every_public_method_of_the_library_is_allowed_or_refused():
    public_callables = set()
    for name in dir(PostgresSaver):
        if not name.startswith("_") and callable(getattr(PostgresSaver, name)):
            public_callables.add(name)
    assert public_callables == ALLOWED_SAVER_METHODS | REFUSED_SAVER_METHODS | {"setup"}
    assert ALLOWED_SAVER_METHODS & REFUSED_SAVER_METHODS == set()


# Plausible arguments for each refused method (a config, a thread id, run ids...).
def plausible_arguments(name: str, run_id) -> tuple:
    config = config_of(run_id)
    thread = str(run_id)
    arguments = {
        "acopy_thread": (thread, str(uuid4())),
        "adelete_for_runs": ([str(uuid4())],),
        "adelete_thread": (thread,),
        "aget": (config,),
        "aget_delta_channel_history": (config,),
        "aget_transcript": (config,),
        "aget_tuple": (config,),
        "alist": (config,),
        "aprune": ([thread],),
        "aput": (config, empty_checkpoint(), {}, {}),
        "aput_writes": (config, [("x", 1)], "task"),
        "copy_thread": (thread, str(uuid4())),
        "delete_for_runs": ([str(uuid4())],),
        "from_conn_string": ("postgresql://nobody@127.0.0.1:1/none",),
        "get": (config,),
        "get_delta_channel_history": (config,),
        "get_transcript": (config,),
        "prune": ([thread],),
        "with_allowlist": ([("http", "HTTPStatus")],),
    }
    return arguments[name]


@pytest.mark.parametrize("name", sorted(REFUSED_SAVER_METHODS))
def test_each_refused_method_raises_and_runs_no_sql(name):
    saver, connection, lease = fake_saver()
    assert name in GuardedSaver.__dict__
    method = getattr(saver, name)
    arguments = plausible_arguments(name, lease.run_id)
    with pytest.raises(CheckpointMethodRefused):
        if name.startswith("a"):
            asyncio.run(method(*arguments))
        else:
            method(*arguments)
    assert connection.uses == []


def test_the_refused_message_is_fixed():
    saver, _connection, _lease = fake_saver()
    with pytest.raises(CheckpointMethodRefused) as error:
        saver.get(config_of(uuid4()))
    assert str(error.value) == "This checkpoint method is not used by the review."


# ---------- The thread guard (S3) ----------


def call_put(saver, config):
    saver.put(config, empty_checkpoint(), {}, {})


def call_put_writes(saver, config):
    saver.put_writes(config, [("visits", ["x"])], "task")


def call_get_tuple(saver, config):
    saver.get_tuple(config)


def call_list(saver, config):
    list(saver.list(config))


def call_delete_thread(saver, config):
    if config is None:
        saver.delete_thread(None)
    else:
        saver.delete_thread(config["configurable"]["thread_id"])


WORKING_METHODS = [call_put, call_put_writes, call_get_tuple, call_list, call_delete_thread]


@pytest.mark.parametrize("call", WORKING_METHODS)
def test_another_runs_thread_is_refused(call):
    saver, connection, _lease = fake_saver()
    with pytest.raises(WrongThread):
        call(saver, config_of(uuid4()))
    assert connection.uses == []


@pytest.mark.parametrize("call", WORKING_METHODS)
def test_a_missing_config_is_refused(call):
    saver, connection, _lease = fake_saver()
    with pytest.raises(WrongThread):
        call(saver, None)
    assert connection.uses == []


def test_wrong_thread_names_no_id():
    assert str(WrongThread()) == "This checkpointer only reads and writes its own run."


def test_another_runs_thread_touches_no_row(leased):
    other_run, other_token = leased_run(new_case())
    other_lease = Lease(run_id=other_run, token=other_token, seconds=LEASE_SECONDS)
    with open_checkpointer(other_lease) as other_saver:
        put_one(other_saver, other_run)
    before = all_rows(other_run)
    assert before[0] == 1

    with open_checkpointer(leased) as saver:
        for call in WORKING_METHODS:
            with pytest.raises(WrongThread):
                call(saver, config_of(other_run))
    assert all_rows(other_run) == before


# ---------- The lease guard (S4) ----------


def test_a_graph_with_the_saver_writes_checkpoints_and_renews_the_lease(leased):
    seen = []

    class RecordingSaver(GuardedSaver):
        def put(self, config, checkpoint, metadata, new_versions):
            result = super().put(config, checkpoint, metadata, new_versions)
            seen.append(lease_until_of(leased.run_id))
            return result

    first = lease_until_of(leased.run_id)
    with open_checkpointer(leased) as saver:
        recording = RecordingSaver(saver.conn, leased)
        graph = one_node_graph(recording)
        state = graph.invoke({"visits": []}, config_of(leased.run_id), durability="sync")
    assert state == {"visits": ["work"]}
    assert rows_of("checkpoints", leased.run_id) >= 2
    # The lease moved forward after every put.
    assert len(seen) >= 2
    previous = first
    for value in seen:
        assert value > previous
        previous = value


def test_put_with_a_lost_lease_raises_and_saves_nothing(leased):
    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
        before = rows_of("checkpoints", leased.run_id)
        change_token(leased.run_id)
        with pytest.raises(LeaseLost):
            put_one(saver, leased.run_id)
        # The connection is usable afterwards (the transaction was rolled back).
        assert saver.conn.execute("SELECT 1 AS one").fetchone() == {"one": 1}
    assert before == 1
    assert rows_of("checkpoints", leased.run_id) == before


def test_put_writes_with_a_lost_lease_raises_and_saves_nothing(leased):
    with open_checkpointer(leased) as saver:
        config = put_one(saver, leased.run_id)
        saver.put_writes(config, [("visits", ["a"])], "task-1")
        before = rows_of("checkpoint_writes", leased.run_id)
        change_token(leased.run_id)
        with pytest.raises(LeaseLost):
            saver.put_writes(config, [("visits", ["b"])], "task-2")
    assert before == 1
    assert rows_of("checkpoint_writes", leased.run_id) == before


def test_put_with_the_run_stopped_raises(leased):
    with open_checkpointer(leased) as saver:
        stop_run(leased.run_id)
        with pytest.raises(LeaseLost):
            put_one(saver, leased.run_id)
    assert rows_of("checkpoints", leased.run_id) == 0


def test_delete_thread_with_a_lost_lease_deletes_nothing(leased):
    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
        change_token(leased.run_id)
        with pytest.raises(LeaseLost):
            saver.delete_thread(str(leased.run_id))
    assert rows_of("checkpoints", leased.run_id) == 1


def test_delete_thread_with_the_lease_deletes_the_thread(leased):
    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
        saver.delete_thread(str(leased.run_id))
    assert all_rows(leased.run_id) == (0, 0, 0)


def test_a_lost_lease_leaves_the_graph_as_lease_lost(leased):
    counts_at_the_change = []

    def lose_the_lease():
        change_token(leased.run_id)
        counts_at_the_change.append(all_rows(leased.run_id))

    with open_checkpointer(leased) as saver:
        graph = one_node_graph(saver, lose_the_lease)
        with pytest.raises(LeaseLost):
            graph.invoke({"visits": []}, config_of(leased.run_id), durability="sync")
    # Setup check: checkpoints were saved before the token changed.
    assert counts_at_the_change[0][0] >= 1
    # Nothing was saved after the token changed.
    assert all_rows(leased.run_id) == counts_at_the_change[0]


# ---------- Error objects are saved by type only (hard rule 4) ----------


def test_an_error_is_saved_without_its_message(case_a, leased):  # noqa: F811
    with Session(engine) as session:
        page_text = session.scalar(
            select(PageRow.text).where(PageRow.document_id == case_a["trading"])
        )
    line = ""
    for candidate in page_text.splitlines():
        if len(candidate.strip()) >= 12:
            line = candidate.strip()
            break
    # Setup check: a real line of a seeded page.
    assert len(line) >= 12

    def fail():
        raise ValueError(line)

    with open_checkpointer(leased) as saver:
        graph = one_node_graph(saver, fail)
        with pytest.raises(ValueError):
            graph.invoke({"visits": []}, config_of(leased.run_id), durability="sync")

    with Session(engine) as session:
        rows = session.execute(
            text("SELECT channel, blob FROM checkpoint_writes WHERE thread_id = :t"),
            {"t": str(leased.run_id)},
        ).all()
    error_rows = 0
    for row in rows:
        assert line.encode("utf-8") not in bytes(row.blob)
        if row.channel == LANGGRAPH_ERROR_CHANNEL:
            error_rows = error_rows + 1
    assert error_rows == 1


# ---------- The connection ----------


def test_the_checkpoint_connection_has_its_limits(leased):
    with open_checkpointer(leased) as saver:
        connection = saver.conn
        assert connection.execute("SHOW statement_timeout").fetchone() == {
            "statement_timeout": "30s"
        }
        isolation = connection.execute("SHOW transaction_isolation").fetchone()
        assert isolation == {"transaction_isolation": "read committed"}
        assert connection.info.get_parameters()["connect_timeout"] == "3"
        assert connection.autocommit is True
    assert connection.closed


def test_the_connection_is_closed_when_the_body_raised(leased):
    with pytest.raises(RuntimeError):
        with open_checkpointer(leased) as saver:
            connection = saver.conn
            raise RuntimeError("boom")
    assert connection.closed


def test_checkpoint_url_names_the_test_database():
    url = checkpoint_url()
    assert url.startswith("postgresql://")
    assert url.split("?")[0].endswith("/finsight_test")


def test_url_options_never_replace_the_connection_limits(monkeypatch, leased):
    # M8: a DATABASE_URL with its own connect_timeout and statement_timeout.
    base = database.connection.engine.url.render_as_string(hide_password=False)
    url = base + "?connect_timeout=60&options=-c%20statement_timeout%3D0"
    monkeypatch.setenv("DATABASE_URL", url)
    test_engine = create_engine(url)
    monkeypatch.setattr(database.connection, "engine", test_engine)
    try:
        assert "connect_timeout" not in checkpoint_url()
        assert "options" not in checkpoint_url()
        with open_checkpointer(leased) as saver:
            timeout = saver.conn.execute("SHOW statement_timeout").fetchone()
            assert timeout == {"statement_timeout": "30s"}
            assert saver.conn.info.get_parameters()["connect_timeout"] == "3"
    finally:
        test_engine.dispose()


# ---------- The strict serializer (M9) ----------


def test_a_stored_object_of_an_unsafe_type_loads_as_a_plain_value(leased):
    import psycopg

    # A permissive saver (the library's default) writes an HTTPStatus into the thread.
    # Inside a list: a bare int (HTTPStatus is one) is stored inline as JSON, not as a
    # msgpack blob, and would never reach the serializer.
    with psycopg.connect(
        checkpoint_url(), autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as connection:
        permissive = PostgresSaver(connection, serde=JsonPlusSerializer())
        checkpoint = empty_checkpoint()
        version = permissive.get_next_version(None, None)
        checkpoint["channel_values"] = {"status": [HTTPStatus.OK]}
        checkpoint["channel_versions"] = {"status": version}
        metadata = {"source": "input", "step": -1, "parents": {}}
        permissive.put(config_of(leased.run_id), checkpoint, metadata, {"status": version})

    with open_checkpointer(leased) as saver:
        saved = saver.get_tuple(config_of(leased.run_id))
    # Setup check: the value was really stored as a blob.
    assert rows_of("checkpoint_blobs", leased.run_id) == 1
    value = saved.checkpoint["channel_values"]["status"]
    assert value == [200]
    assert not isinstance(value[0], HTTPStatus)


def test_a_graph_with_the_saver_resumes_from_its_checkpoint(leased):
    calls = {"first": 0, "second": 0}

    def first(state: CountState) -> dict:
        calls["first"] = calls["first"] + 1
        return {"visits": ["first"]}

    def second(state: CountState) -> dict:
        calls["second"] = calls["second"] + 1
        if calls["second"] == 1:
            raise Killed()
        return {"visits": ["second"]}

    config = config_of(leased.run_id)
    with open_checkpointer(leased) as saver:
        builder = StateGraph(CountState)
        builder.add_node("first", first)
        builder.add_node("second", second)
        builder.add_edge(START, "first")
        builder.add_edge("first", "second")
        builder.add_edge("second", END)
        graph = builder.compile(checkpointer=saver)
        with pytest.raises(Killed):
            graph.invoke({"visits": []}, config, durability="sync")
        state = graph.invoke(None, config, durability="sync")
    assert state == {"visits": ["first", "second"]}
    assert calls == {"first": 1, "second": 2}


# ---------- Deleting checkpoints ----------


def test_delete_checkpoints_removes_only_the_runs_thread(leased):
    other_run, other_token = leased_run(new_case())
    other_lease = Lease(run_id=other_run, token=other_token, seconds=LEASE_SECONDS)
    for lease in (leased, other_lease):
        with open_checkpointer(lease) as saver:
            graph = one_node_graph(saver)
            graph.invoke({"visits": []}, config_of(lease.run_id), durability="sync")
    other_before = all_rows(other_run)
    assert all_rows(leased.run_id)[0] >= 2

    with Session(engine) as session:
        delete_checkpoints(session, leased.run_id)
        session.commit()
    assert all_rows(leased.run_id) == (0, 0, 0)
    assert all_rows(other_run) == other_before


def test_delete_orphan_checkpoints_keeps_only_active_reviews(leased):
    # A running review (kept), an ended run, a run of a deleted case, and a thread
    # that is no run at all.
    ended_run, ended_token = leased_run(new_case())
    gone_run, gone_token = leased_run(new_case())
    leases = [
        leased,
        Lease(run_id=ended_run, token=ended_token, seconds=LEASE_SECONDS),
        Lease(run_id=gone_run, token=gone_token, seconds=LEASE_SECONDS),
    ]
    for lease in leases:
        with open_checkpointer(lease) as saver:
            put_one(saver, lease.run_id)
    stray = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint, "
                "metadata) VALUES (:t, '', 'x', '{}', '{}')"
            ),
            {"t": str(stray)},
        )
        connection.execute(
            text("DELETE FROM credit_cases WHERE id = (SELECT case_id FROM agent_runs WHERE id = :r)"),
            {"r": gone_run},
        )
    stop_run(ended_run)

    with Session(engine) as session:
        removed = delete_orphan_checkpoints(session)
        session.commit()
    assert removed == 3
    assert rows_of("checkpoints", leased.run_id) == 1
    assert rows_of("checkpoints", ended_run) == 0
    assert rows_of("checkpoints", gone_run) == 0
    assert rows_of("checkpoints", stray) == 0


def test_end_review_run_deletes_the_checkpoints(leased):
    from agents.review_store import end_review_run

    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
    assert rows_of("checkpoints", leased.run_id) == 1
    assert end_review_run(leased.run_id, "error", None, None, lease=leased) is True
    assert all_rows(leased.run_id) == (0, 0, 0)


def test_end_review_run_with_a_stale_token_keeps_the_checkpoints(leased):
    from agents.review_store import end_review_run

    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
    change_token(leased.run_id)
    assert end_review_run(leased.run_id, "error", None, None, lease=leased) is False
    assert rows_of("checkpoints", leased.run_id) == 1


# ---------- Test database hygiene (R4) ----------

# Set by the first test below; the second checks that the conftest emptied the tables.
hygiene = {"wrote_a_checkpoint": False}


def test_hygiene_1_write_a_checkpoint(leased):
    with open_checkpointer(leased) as saver:
        put_one(saver, leased.run_id)
    assert rows_of("checkpoints", leased.run_id) == 1
    hygiene["wrote_a_checkpoint"] = True


def test_hygiene_2_the_next_test_starts_with_empty_checkpoint_tables():
    # Setup check: the test before this one ran and wrote a row.
    assert hygiene["wrote_a_checkpoint"]
    with Session(engine) as session:
        for table in CHECKPOINT_DATA_TABLES:
            assert session.scalar(text(f"SELECT count(*) FROM {table}")) == 0
        assert session.scalar(text("SELECT count(*) FROM checkpoint_migrations")) == 10
