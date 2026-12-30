# The migration that adds the audit log (spec 02b, R1 and R4): the table, its checks,
# and the trigger that refuses UPDATE and DELETE.
# Through the lock, like every backend test: conftest.py empties finsight_test first.

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from database.connection import engine
from database.tables import AUDIT_ACTIONS

PREVIOUS_REVISION = "f4b8d2a6c913"
ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")
REFUSED = "audit events cannot be changed or deleted"


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def insert_event(connection, action: str = "case_created", actor: str = "analyst", detail=None):
    event_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO audit_events (id, case_id, actor, action, detail) "
            "VALUES (:id, :case_id, :actor, :action, :detail)"
        ),
        {"id": event_id, "case_id": uuid4(), "actor": actor, "action": action, "detail": detail},
    )
    return event_id


def function_exists(connection) -> bool:
    found = connection.scalar(
        text("SELECT count(*) FROM pg_proc WHERE proname = 'audit_events_refuse_change'")
    )
    return found == 1


def column_default(connection, column: str):
    return connection.scalar(
        text(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name = 'audit_events' AND column_name = :column"
        ),
        {"column": column},
    )


# ---------- The table (R1) ----------


def test_an_insert_works_and_the_database_fills_seq_and_time():
    with engine.begin() as connection:
        event_id = insert_event(connection)
        row = connection.execute(
            text("SELECT seq, happened_at FROM audit_events WHERE id = :id"), {"id": event_id}
        ).one()
    assert row.seq >= 1
    assert row.happened_at is not None


def test_seq_counts_up_and_the_time_is_the_insert_moment():
    with engine.begin() as connection:
        first = insert_event(connection)
        second = insert_event(connection)
        rows = connection.execute(
            text("SELECT id, seq, happened_at FROM audit_events ORDER BY seq")
        ).all()
    assert rows[0].id == first and rows[1].id == second
    assert rows[1].seq > rows[0].seq
    # clock_timestamp(), not now(): two inserts in one transaction get different times.
    assert rows[1].happened_at > rows[0].happened_at


def test_the_columns_have_the_spec_defaults():
    with engine.begin() as connection:
        assert "clock_timestamp()" in column_default(connection, "happened_at")
        identity = connection.scalar(
            text(
                "SELECT identity_generation FROM information_schema.columns "
                "WHERE table_name = 'audit_events' AND column_name = 'seq'"
            )
        )
    assert identity == "ALWAYS"


def test_seq_cannot_be_set_by_hand():
    with pytest.raises(DBAPIError) as raised:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO audit_events (id, seq, case_id, actor, action) "
                    "VALUES (:id, 5, :case_id, 'analyst', 'case_created')"
                ),
                {"id": uuid4(), "case_id": uuid4()},
            )
    assert "non-DEFAULT value" in str(raised.value)


@pytest.mark.parametrize("action", AUDIT_ACTIONS)
def test_every_action_is_accepted(action):
    with engine.begin() as connection:
        insert_event(connection, action)


@pytest.mark.parametrize("action", ["case_viewed", "", "CASE_CREATED", "case_created "])
def test_another_action_is_refused(action):
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_event(connection, action)


@pytest.mark.parametrize("actor", ["Sara", "", "Analyst"])
def test_another_actor_is_refused(actor):
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_event(connection, actor=actor)


def test_the_detail_holds_at_most_255_characters():
    with engine.begin() as connection:
        insert_event(connection, detail="x" * 255)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_event(connection, detail="x" * 256)


def test_the_case_id_is_not_a_foreign_key():
    # An event for a case that does not exist is accepted: the history outlives the case.
    with engine.begin() as connection:
        insert_event(connection)
        foreign_keys = connection.scalar(
            text(
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE table_name = 'audit_events' AND constraint_type = 'FOREIGN KEY'"
            )
        )
    assert foreign_keys == 0


def test_the_case_and_seq_index_exists():
    with engine.begin() as connection:
        definition = connection.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_audit_events_case_seq'")
        )
    assert definition is not None
    assert "(case_id, seq)" in definition


# ---------- Append-only (R4) ----------


def test_an_update_is_refused():
    with engine.begin() as connection:
        event_id = insert_event(connection)
    with pytest.raises(ProgrammingError) as raised:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE audit_events SET detail = 'changed' WHERE id = :id"), {"id": event_id}
            )
    assert REFUSED in str(raised.value)


def test_a_delete_is_refused():
    with engine.begin() as connection:
        event_id = insert_event(connection)
    with pytest.raises(ProgrammingError) as raised:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM audit_events WHERE id = :id"), {"id": event_id})
    assert REFUSED in str(raised.value)
    with engine.begin() as connection:
        count = connection.scalar(text("SELECT count(*) FROM audit_events"))
    assert count == 1


def test_the_downgrade_removes_the_table_and_the_function(back_at_head_afterwards):
    with engine.begin() as connection:
        insert_event(connection)
        assert function_exists(connection)

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT to_regclass('audit_events')")) is None
        assert not function_exists(connection)

    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        assert function_exists(connection)
        insert_event(connection)
        assert connection.scalar(text("SELECT count(*) FROM audit_events")) == 1


def test_the_migration_writes_the_names_by_hand():
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    found = list(script_folder.glob("*_add_audit_events.py"))
    assert len(found) == 1
    source = found[0].read_text()
    assert "from database" not in source
    assert "from audit" not in source
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in source
    # Spec 17 added two words and spec 19 one, each with its own migration.
    for name in ("*_add_figure_corrections.py", "*_add_case_deleted_event.py"):
        later = list(script_folder.glob(name))
        assert len(later) == 1
        source = source + later[0].read_text()
    for action in AUDIT_ACTIONS:
        assert f"'{action}'" in source
