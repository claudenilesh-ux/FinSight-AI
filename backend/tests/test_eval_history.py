"""Saving an eval run in the app database (spec 09a, R6): database/eval_history.py."""

# conftest.py has pointed DATABASE_URL at finsight_test, upgraded it to head, and
# empties eval_runs and eval_scores before each test.

from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError, OperationalError
from sqlalchemy.orm import Session

from database.connection import engine
from database.eval_history import is_at_head, reached_pass_mark, record_eval_run
from database.tables import EvalRunRow, EvalScoreRow

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")
PREVIOUS_REVISION = "5dc6068c63f2"


def database_url() -> str:
    return engine.url.render_as_string(hide_password=False)


def metric(suite, name, value, detail, pass_mark, higher_is_better) -> dict:
    return {
        "suite": suite,
        "metric": name,
        "value": value,
        "detail": detail,
        "pass_mark": pass_mark,
        "higher_is_better": higher_is_better,
    }


# A results file as run.py writes it (spec 09a, "Shared contract").
def sample_results() -> dict:
    return {
        "format": 1,
        "started_at": "2026-12-22T10:00:00+00:00",
        "finished_at": "2026-12-22T10:10:12.400000+00:00",
        "duration_seconds": 612.44,
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": False,
        "provider": "mock",
        "llm_model": "mock",
        "embedding_model": "mock-hash-v1",
        "prompt_versions": {"agent_step": 2, "explain_ratio": 1},
        "prompts_folder_default": True,
        "suites": ["ask", "retrieval"],
        "full_run": False,
        "suite_seconds": {"ask": 12.3, "retrieval": 40.1},
        "rows_passed": 30,
        "rows_total": 30,
        "passed": True,
        "metrics": [
            metric("ask", "citation_accuracy", 0.7647, "13 of 17", 0.7059, True),
            metric("ask", "key_fact_hits", 0.2941, "5 of 17", None, True),
            metric("ask", "leaked_citations", 0.0, "0", 0.0, False),
            metric("ask", "wrong_abstentions", 2.0, "2", 1.0, False),
            metric("retrieval", "hybrid_mrr_at_5", 0.781, "0.781", 0.65, True),
        ],
    }


def saved_runs(session) -> list[EvalRunRow]:
    return list(session.scalars(select(EvalRunRow)).all())


def saved_scores(session) -> dict[str, EvalScoreRow]:
    scores = {}
    for row in session.scalars(select(EvalScoreRow)).all():
        scores[f"{row.suite}/{row.metric}"] = row
    return scores


# ---------------------------------------------------------------------------
# record_eval_run
# ---------------------------------------------------------------------------


def test_a_run_and_its_scores_are_saved():
    run_id = record_eval_run(database_url(), sample_results(), "pass")

    with Session(engine) as session:
        runs = saved_runs(session)
        assert len(runs) == 1
        run = runs[0]
        assert run.id == run_id
        assert run.started_at.isoformat() == "2026-12-22T10:00:00+00:00"
        assert run.duration_seconds == Decimal("612.4")
        assert run.git_commit == "0123456789abcdef0123456789abcdef01234567"
        assert run.git_dirty is False
        assert run.provider == "mock"
        assert run.llm_model == "mock"
        assert run.embedding_model == "mock-hash-v1"
        assert run.prompt_versions == {"agent_step": 2, "explain_ratio": 1}
        assert run.prompts_folder_default is True
        assert run.suites == ["ask", "retrieval"]
        assert run.full_run is False
        assert run.suite_seconds == {"ask": 12.3, "retrieval": 40.1}
        assert run.rows_passed == 30
        assert run.rows_total == 30
        assert run.passed is True
        assert run.gate_result == "pass"
        assert run.created_at is not None

        scores = saved_scores(session)
        assert len(scores) == 5
        accuracy = scores["ask/citation_accuracy"]
        assert accuracy.run_id == run_id
        assert accuracy.value == Decimal("0.7647")
        assert accuracy.pass_mark == Decimal("0.7059")
        assert accuracy.detail == "13 of 17"
        assert accuracy.higher_is_better is True


def test_passed_follows_the_direction_and_the_pass_mark():
    record_eval_run(database_url(), sample_results(), None)
    with Session(engine) as session:
        scores = saved_scores(session)
    # Higher is better, above its mark.
    assert scores["ask/citation_accuracy"].passed is True
    assert scores["retrieval/hybrid_mrr_at_5"].passed is True
    # No pass mark: no pass or fail.
    assert scores["ask/key_fact_hits"].passed is None
    # Lower is better, exactly on its mark of 0.
    assert scores["ask/leaked_citations"].passed is True
    # Lower is better, above its mark of 1.
    assert scores["ask/wrong_abstentions"].passed is False


def test_a_run_without_the_gate_has_no_gate_result():
    record_eval_run(database_url(), sample_results(), None)
    with Session(engine) as session:
        assert saved_runs(session)[0].gate_result is None


def test_a_run_without_git_is_saved_with_empty_git_values():
    results = sample_results()
    results["git_commit"] = None
    results["git_dirty"] = None
    record_eval_run(database_url(), results, "error")
    with Session(engine) as session:
        run = saved_runs(session)[0]
    assert run.git_commit is None
    assert run.git_dirty is None
    assert run.gate_result == "error"


def test_an_ollama_run_is_saved():
    results = sample_results()
    results["provider"] = "ollama"
    results["llm_model"] = "llama3.2:3b"
    results["embedding_model"] = "nomic-embed-text"
    record_eval_run(database_url(), results, None)
    with Session(engine) as session:
        assert saved_runs(session)[0].provider == "ollama"


def test_two_runs_are_two_rows():
    first = record_eval_run(database_url(), sample_results(), "pass")
    second = record_eval_run(database_url(), sample_results(), "fail")
    assert first != second
    with Session(engine) as session:
        assert len(saved_runs(session)) == 2
        count = session.scalar(text("SELECT count(*) FROM eval_scores"))
    assert count == 10


# One transaction: a bad metric saves neither the run nor any score.
@pytest.mark.parametrize(
    "bad_metric",
    [
        metric("ask", "Bad Name", 0.5, "1 of 2", None, True),
        metric("ask", "not_finite", float("nan"), "?", None, True),
        metric("ask", "citation_accuracy", 0.5, "a second time", None, True),
    ],
)
def test_a_bad_metric_saves_nothing(bad_metric):
    results = sample_results()
    results["metrics"].append(bad_metric)
    with pytest.raises(IntegrityError):
        record_eval_run(database_url(), results, "pass")
    with Session(engine) as session:
        assert saved_runs(session) == []
        assert session.scalar(text("SELECT count(*) FROM eval_scores")) == 0


# An infinite value is refused by the Numeric column itself (DataError).
def test_an_infinite_metric_saves_nothing():
    results = sample_results()
    results["metrics"].append(metric("ask", "endless", float("inf"), "?", None, True))
    with pytest.raises(DataError):
        record_eval_run(database_url(), results, "pass")
    with Session(engine) as session:
        assert saved_runs(session) == []
        assert session.scalar(text("SELECT count(*) FROM eval_scores")) == 0


def test_a_bad_run_value_saves_nothing():
    results = sample_results()
    results["rows_passed"] = 31
    with pytest.raises(IntegrityError):
        record_eval_run(database_url(), results, "pass")
    with Session(engine) as session:
        assert saved_runs(session) == []


@pytest.mark.parametrize(
    "value, pass_mark, higher_is_better, expected",
    [
        (Decimal("0.7059"), Decimal("0.7059"), True, True),
        (Decimal("0.7058"), Decimal("0.7059"), True, False),
        (Decimal("0"), Decimal("0"), False, True),
        (Decimal("1"), Decimal("0"), False, False),
        (Decimal("0.5"), None, True, None),
        (Decimal("0.5"), None, False, None),
    ],
)
def test_reached_pass_mark(value, pass_mark, higher_is_better, expected):
    assert reached_pass_mark(value, pass_mark, higher_is_better) is expected


# ---------------------------------------------------------------------------
# is_at_head
# ---------------------------------------------------------------------------


def test_the_test_database_is_at_head():
    assert is_at_head(database_url()) is True


def test_a_database_behind_head_is_not_at_head():
    try:
        command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
        assert is_at_head(database_url()) is False
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")
    assert is_at_head(database_url()) is True


# A database that cannot be reached is "could not be checked", never "behind":
# is_at_head raises, and run.py prints only the error's type (build verifier, F3).
def test_a_database_that_cannot_be_reached_raises():
    # Port 1 on this computer: nothing listens there, so the connection is refused.
    unreachable = engine.url.set(host="127.0.0.1", port=1).render_as_string(hide_password=False)
    with pytest.raises(OperationalError):
        is_at_head(unreachable)


def test_a_database_that_does_not_exist_raises():
    missing = engine.url.set(database="finsight_no_such_database")
    with pytest.raises(OperationalError):
        is_at_head(missing.render_as_string(hide_password=False))
