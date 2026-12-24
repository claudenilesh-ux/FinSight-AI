# The migration that adds the "model_quota" stop reason (2026-12-24): a memo run or a
# review agent stopped by a used-up daily model quota (Gemini's free tier) says so.
# Through the lock, like every backend test: conftest.py empties finsight_test first.

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database.connection import engine
from test_migration_review import insert_case, insert_run, insert_task, review_run

PREVIOUS_REVISION = "c9e1f4b7a2d6"
ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def insert_quota_rows(connection) -> None:
    insert_run(connection, insert_case(connection), "single", "stopped", "model_quota")
    insert_task(connection, review_run(connection), "writer", 1, "stopped", "model_quota", True)


def reasons(connection, table: str) -> list:
    rows = connection.execute(text(f"SELECT stop_reason FROM {table} ORDER BY stop_reason"))
    found = []
    for row in rows:
        found.append(row[0])
    return found


def test_a_run_and_a_task_accept_model_quota():
    with engine.begin() as connection:
        insert_quota_rows(connection)
        assert reasons(connection, "agent_runs") == ["model_quota", None]
        assert reasons(connection, "agent_tasks") == ["model_quota"]


def test_downgrade_renames_model_quota_and_refuses_it(back_at_head_afterwards):
    with engine.begin() as connection:
        insert_quota_rows(connection)

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    with engine.begin() as connection:
        assert "model_quota" not in reasons(connection, "agent_runs")
        assert reasons(connection, "agent_tasks") == ["model_unavailable"]
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_quota_rows(connection)

    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        insert_quota_rows(connection)


def test_the_migration_writes_the_names_by_hand():
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    found = list(script_folder.glob("*_add_model_quota_stop_reason.py"))
    assert len(found) == 1
    source = found[0].read_text()
    assert "from agents" not in source
    assert "from database" not in source
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in source
