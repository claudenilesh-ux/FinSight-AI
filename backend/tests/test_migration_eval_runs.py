"""The spec 09a migration: the eval_runs and eval_scores tables and their checks (R7)."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head,
# and empties every table (eval_runs too) before each test.

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from database.connection import engine

# The revision before this migration (spec 08b, review resume).
PREVIOUS_REVISION = "5dc6068c63f2"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")
MIGRATION_FOLDER = Path(__file__).parents[1] / "migrations" / "versions"

RUN_CHECKS = [
    "ck_eval_runs_times",
    "ck_eval_runs_duration",
    "ck_eval_runs_git_commit",
    "ck_eval_runs_provider",
    "ck_eval_runs_suites",
    "ck_eval_runs_rows",
    "ck_eval_runs_gate_result",
]
SCORE_CHECKS = [
    "ck_eval_scores_suite",
    "ck_eval_scores_metric",
    "ck_eval_scores_value_finite",
    "ck_eval_scores_pass_mark_finite",
    "ck_eval_scores_passed",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def migration_file() -> Path:
    found = list(MIGRATION_FOLDER.glob("*_add_eval_runs.py"))
    assert len(found) == 1
    return found[0]


def table_names() -> list[str]:
    with engine.connect() as connection:
        return inspect(connection).get_table_names()


def check_names(table: str) -> list[str]:
    with engine.connect() as connection:
        names = []
        for check in inspect(connection).get_check_constraints(table):
            names.append(check["name"])
        return names


def good_run_columns() -> dict:
    """A run that passes every check."""
    started = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    return {
        "id": uuid4(),
        "started_at": started,
        "finished_at": started + timedelta(seconds=612),
        "duration_seconds": 612.4,
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": False,
        "provider": "mock",
        "llm_model": "mock",
        "embedding_model": "mock-hash-v1",
        "prompt_versions": '{"explain_ratio": 1}',
        "suites": ["ask"],
        "full_run": False,
        "prompts_folder_default": True,
        "suite_seconds": '{"ask": 12.3}',
        "rows_passed": 26,
        "rows_total": 26,
        "passed": True,
        "gate_result": None,
    }


def insert_run(connection, changes: dict | None = None):
    columns = good_run_columns()
    if changes is not None:
        columns.update(changes)
    connection.execute(
        text(
            "INSERT INTO eval_runs (id, started_at, finished_at, duration_seconds, git_commit, "
            "git_dirty, provider, llm_model, embedding_model, prompt_versions, suites, "
            "full_run, prompts_folder_default, suite_seconds, rows_passed, rows_total, "
            "passed, gate_result) VALUES (:id, :started_at, :finished_at, :duration_seconds, "
            ":git_commit, :git_dirty, :provider, :llm_model, :embedding_model, "
            "CAST(:prompt_versions AS jsonb), CAST(:suites AS varchar(30)[]), :full_run, "
            ":prompts_folder_default, CAST(:suite_seconds AS jsonb), :rows_passed, "
            ":rows_total, :passed, :gate_result)"
        ),
        columns,
    )
    return columns["id"]


def good_score_columns(run_id) -> dict:
    """A score that passes every check."""
    return {
        "id": uuid4(),
        "run_id": run_id,
        "suite": "ask",
        "metric": "citation_accuracy",
        "value": "0.7647",
        "pass_mark": "0.7059",
        "detail": "13 of 17",
        "higher_is_better": True,
        "passed": True,
    }


def insert_score(connection, run_id, changes: dict | None = None) -> None:
    columns = good_score_columns(run_id)
    if changes is not None:
        columns.update(changes)
    connection.execute(
        text(
            "INSERT INTO eval_scores (id, run_id, suite, metric, value, pass_mark, detail, "
            "higher_is_better, passed) VALUES (:id, :run_id, :suite, :metric, "
            "CAST(:value AS numeric), CAST(:pass_mark AS numeric), :detail, "
            ":higher_is_better, :passed)"
        ),
        columns,
    )


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


# ---------------------------------------------------------------------------
# The migration file, upgrade, downgrade, alembic check
# ---------------------------------------------------------------------------


def test_the_migration_follows_the_review_resume_migration():
    source = migration_file().read_text()
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in source


def test_the_migration_does_not_import_our_code():
    """Frozen: the migration never changes when the code changes."""
    source = migration_file().read_text()
    assert "from database" not in source
    assert "from ai" not in source


def test_upgrade_downgrade_upgrade(back_at_head_afterwards):
    assert "eval_runs" in table_names()
    assert "eval_scores" in table_names()

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    assert "eval_runs" not in table_names()
    assert "eval_scores" not in table_names()

    command.upgrade(ALEMBIC_CONFIG, "head")
    assert "eval_runs" in table_names()
    assert "eval_scores" in table_names()
    assert sorted(check_names("eval_runs")) == sorted(RUN_CHECKS)
    assert sorted(check_names("eval_scores")) == sorted(SCORE_CHECKS)


def test_alembic_check_finds_no_difference():
    """The Python tables and the migrations agree."""
    command.check(ALEMBIC_CONFIG)


def test_the_scores_have_their_index_and_unique_rule():
    with engine.connect() as connection:
        inspector = inspect(connection)
        index_names = []
        for index in inspector.get_indexes("eval_scores"):
            index_names.append(index["name"])
        unique_names = []
        for unique in inspector.get_unique_constraints("eval_scores"):
            unique_names.append(unique["name"])
    assert "ix_eval_scores_run_id" in index_names
    assert "uq_eval_scores_run_suite_metric" in unique_names


# ---------------------------------------------------------------------------
# Good rows are accepted
# ---------------------------------------------------------------------------


def test_a_good_run_and_score_are_accepted():
    with engine.begin() as connection:
        run_id = insert_run(connection)
        insert_score(connection, run_id)
        # A score without a pass mark has no pass or fail.
        insert_score(
            connection,
            run_id,
            {"metric": "key_fact_hits", "pass_mark": None, "passed": None},
        )
        count = connection.scalar(text("SELECT count(*) FROM eval_scores"))
    assert count == 2


def test_a_run_without_git_and_gate_is_accepted():
    with engine.begin() as connection:
        insert_run(connection, {"git_commit": None, "git_dirty": None, "gate_result": None})


@pytest.mark.parametrize("gate_result", ["pass", "fail", "error"])
def test_each_gate_result_is_accepted(gate_result):
    with engine.begin() as connection:
        insert_run(connection, {"gate_result": gate_result})


def test_deleting_a_run_deletes_its_scores():
    with engine.begin() as connection:
        run_id = insert_run(connection)
        insert_score(connection, run_id)
        connection.execute(text("DELETE FROM eval_runs WHERE id = :id"), {"id": run_id})
        count = connection.scalar(text("SELECT count(*) FROM eval_scores"))
    assert count == 0


# ---------------------------------------------------------------------------
# One bad row per check: each breaks only that check
# ---------------------------------------------------------------------------

STARTED = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)

BAD_RUNS = [
    ({"finished_at": STARTED - timedelta(seconds=1)}, "ck_eval_runs_times"),
    ({"duration_seconds": -0.1}, "ck_eval_runs_duration"),
    ({"git_commit": "0123456789ABCDEF0123456789ABCDEF01234567"}, "ck_eval_runs_git_commit"),
    ({"git_commit": "abc1234"}, "ck_eval_runs_git_commit"),
    ({"provider": "claude"}, "ck_eval_runs_provider"),
    ({"suites": []}, "ck_eval_runs_suites"),
    ({"rows_passed": 27, "rows_total": 26}, "ck_eval_runs_rows"),
    ({"rows_passed": -1}, "ck_eval_runs_rows"),
    ({"gate_result": "maybe"}, "ck_eval_runs_gate_result"),
]


@pytest.mark.parametrize("changes, check", BAD_RUNS)
def test_each_run_check_refuses_its_bad_run(changes, check):
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_run(connection, changes)
    assert check in str(error.value)


BAD_SCORES = [
    ({"suite": "Ask"}, "ck_eval_scores_suite"),
    ({"suite": "ask-suite"}, "ck_eval_scores_suite"),
    ({"metric": "citation accuracy"}, "ck_eval_scores_metric"),
    ({"value": "NaN"}, "ck_eval_scores_value_finite"),
    ({"pass_mark": "NaN"}, "ck_eval_scores_pass_mark_finite"),
    ({"pass_mark": None}, "ck_eval_scores_passed"),
    ({"passed": None}, "ck_eval_scores_passed"),
]


@pytest.mark.parametrize("changes, check", BAD_SCORES)
def test_each_score_check_refuses_its_bad_score(changes, check):
    with engine.begin() as connection:
        run_id = insert_run(connection)
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_score(connection, run_id, changes)
    assert check in str(error.value)


# Infinity never reaches the check: a Numeric(12, 4) column cannot hold it at all.
@pytest.mark.parametrize(
    "changes",
    [
        {"value": "Infinity"},
        {"value": "-Infinity"},
        {"pass_mark": "Infinity"},
        {"pass_mark": "-Infinity"},
    ],
)
def test_an_infinite_value_is_refused(changes):
    with engine.begin() as connection:
        run_id = insert_run(connection)
    with pytest.raises(DataError, match="cannot hold an infinite value"):
        with engine.begin() as connection:
            insert_score(connection, run_id, changes)


def test_the_same_metric_twice_in_one_run_is_refused():
    with engine.begin() as connection:
        run_id = insert_run(connection)
        insert_score(connection, run_id)
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert_score(connection, run_id)
    assert "uq_eval_scores_run_suite_metric" in str(error.value)
