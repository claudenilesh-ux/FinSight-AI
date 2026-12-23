# The migration that lets an eval run record the provider "gemini" (spec 11e, R10).
# Through the lock, like every backend test: conftest.py empties finsight_test first.

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database.connection import engine
from test_migration_eval_runs import insert_run

PREVIOUS_REVISION = "b8d2f4a6c913"
ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def gemini_run(connection):
    return insert_run(connection, {"provider": "gemini", "llm_model": "gemini-3.5-flash-lite"})


def run_providers(connection) -> list:
    rows = connection.execute(text("SELECT provider, llm_model FROM eval_runs"))
    found = []
    for row in rows:
        found.append((row[0], row[1]))
    return found


def test_a_run_accepts_gemini():
    with engine.begin() as connection:
        gemini_run(connection)
        assert run_providers(connection) == [("gemini", "gemini-3.5-flash-lite")]


def test_another_provider_is_still_refused():
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_run(connection, {"provider": "openai"})


def test_downgrade_renames_gemini_runs_and_refuses_new_ones(back_at_head_afterwards):
    with engine.begin() as connection:
        gemini_run(connection)

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    with engine.begin() as connection:
        # Nothing is deleted; the run keeps its Gemini model name.
        assert run_providers(connection) == [("ollama", "gemini-3.5-flash-lite")]
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            gemini_run(connection)

    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        gemini_run(connection)


def test_the_migration_writes_the_names_by_hand():
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    found = list(script_folder.glob("*_add_gemini_eval_provider.py"))
    assert len(found) == 1
    source = found[0].read_text()
    assert "from database" not in source
    assert "from ai" not in source
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in source
