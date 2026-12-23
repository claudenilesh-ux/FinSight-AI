"""The agent job, its time limits and the sweep of lost runs (spec 07, R13 and R17;
spec 08a, R13: the review job in the worker; spec 08b, R11: spec 07's sweep is back to
single runs only, the review's own arq timeout and the review sweep in the worker)."""

import asyncio
import logging
import threading
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, text
from sqlalchemy.orm import Session

import jobs.agent
import worker
from agents.loop import STOP_MESSAGES
from ai.settings import MOCK_MODES
from database.connection import engine
from database.tables import AgentRunRow, AgentTaskRow, MemoRow
from jobs.agent import run_agent_job, sweep_agent_runs
from jobs.queue import RUN_AGENT, RUN_REVIEW
from jobs.review import run_review_job, sweep_review_runs
from jobs.settings import JobSettings, SettingsError, read_job_settings
from jobs.time_limits import (
    arq_agent_timeout,
    arq_review_timeout,
    review_claim_seconds,
    review_lease_seconds,
    worker_lock_seconds,
)
from test_agent_loop import case_a, clock, new_run  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_loop import new_review_run

ENV_EXAMPLE = Path(__file__).parents[2] / ".env.example"


def job_settings(agent_timeout: float = 300) -> JobSettings:
    return JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=120,
        processing_delay_seconds=0,
        index_timeout_seconds=600,
        agent_timeout_seconds=agent_timeout,
    )


def run_row(run_id) -> AgentRunRow:
    with Session(engine) as session:
        return session.get(AgentRunRow, run_id)


# Sets columns of a run in one UPDATE, so the checks see the new row as a whole.
def set_run(run_id, **values) -> None:
    parts = []
    for column in values:
        parts.append(f"{column} = :{column}")
    statement = "UPDATE agent_runs SET " + ", ".join(parts) + " WHERE id = :id"
    with engine.begin() as connection:
        connection.execute(text(statement), {"id": run_id, **values})


def make_run_old(run_id, seconds: float) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_runs SET status_changed_at = now() - :age WHERE id = :id"),
            {"id": run_id, "age": timedelta(seconds=seconds)},
        )


class CountingProvider:
    """Stands in for get_provider(): the job must never ask it for anything here."""

    model = "counting"

    def __init__(self):
        self.calls = 0

    def complete(self, *arguments, **options):
        self.calls = self.calls + 1
        raise AssertionError("no model call was expected")


def use_provider(monkeypatch, provider) -> None:
    def give_provider():
        return provider

    monkeypatch.setattr(jobs.agent, "get_provider", give_provider)


def run_end_lines(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("agent run:"):
            lines.append(record.getMessage())
    return lines


# ---------- The job (R13, R17 a) ----------


def test_the_job_runs_the_loop_in_a_thread(monkeypatch):
    case_id = new_case()
    run_id = new_run(case_id)
    seen = {}

    def fake_run_agent(given_run_id, provider, embedder, timeout_seconds):
        seen["run_id"] = given_run_id
        seen["timeout"] = timeout_seconds
        seen["thread"] = threading.get_ident()
        # A thread made by asyncio.to_thread has no running event loop.
        try:
            asyncio.get_running_loop()
            seen["loop"] = True
        except RuntimeError:
            seen["loop"] = False
        return "completed"

    monkeypatch.setattr(jobs.agent, "run_agent", fake_run_agent)

    async def run_job():
        seen["loop_thread"] = threading.get_ident()
        return await run_agent_job({"settings": job_settings(agent_timeout=123)}, str(run_id))

    assert asyncio.run(run_job()) == "completed"
    assert seen["run_id"] == run_id
    assert isinstance(seen["run_id"], UUID)
    assert seen["timeout"] == 123
    assert seen["thread"] != seen["loop_thread"]
    assert seen["loop"] is False


def test_the_job_runs_a_queued_run_to_its_end(case_a, clock, caplog):  # noqa: F811
    run_id = new_run(case_a["case_id"])
    caplog.set_level(logging.INFO, logger="ai.agent")
    result = asyncio.run(run_agent_job({"settings": job_settings()}, str(run_id)))
    assert result == "completed"
    run = run_row(run_id)
    assert run.status == "completed"
    assert run.steps_used == 8
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert "stop_reason=completed" in lines[0]


def test_a_running_run_is_ended_interrupted_without_a_model_call(monkeypatch, caplog):
    case_id = new_case()
    run_id = new_run(case_id)
    set_run(run_id, status="running")
    provider = CountingProvider()
    use_provider(monkeypatch, provider)
    caplog.set_level(logging.INFO, logger="ai.agent")

    result = asyncio.run(run_agent_job({"settings": job_settings()}, str(run_id)))

    assert result == "interrupted"
    assert provider.calls == 0
    run = run_row(run_id)
    assert run.status == "stopped"
    assert run.stop_reason == "interrupted"
    assert run.finished_at is not None
    assert STOP_MESSAGES["interrupted"] == "The run was interrupted (the worker stopped). Start a new run."
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert "stop_reason=interrupted" in lines[0]


def test_a_completed_run_is_left_alone(monkeypatch):
    case_id = new_case()
    run_id = new_run(case_id)
    set_run(run_id, status="completed", stop_reason="completed")
    provider = CountingProvider()
    use_provider(monkeypatch, provider)

    result = asyncio.run(run_agent_job({"settings": job_settings()}, str(run_id)))

    assert result == "skipped"
    assert provider.calls == 0
    run = run_row(run_id)
    assert run.status == "completed"
    assert run.stop_reason == "completed"


def test_a_stopped_run_is_left_alone():
    case_id = new_case()
    run_id = new_run(case_id)
    set_run(run_id, status="stopped", stop_reason="queue_unavailable")
    assert asyncio.run(run_agent_job({"settings": job_settings()}, str(run_id))) == "skipped"
    assert run_row(run_id).stop_reason == "queue_unavailable"


def test_a_run_that_is_gone_is_skipped():
    assert asyncio.run(run_agent_job({"settings": job_settings()}, str(uuid4()))) == "gone"


# ---------- The sweep (R17 b) ----------


def test_the_sweep_ends_old_queued_and_running_runs(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    # The jobs eval's settings: 2 x (max(130, 210, 180, 300) + 10) = 620 seconds. The
    # review's arq timeout (30 + 60 + 30 + 30 + 4 x 30 + 30 = 300 s, spec 08b) wins.
    settings = JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=10,
        processing_delay_seconds=0,
        index_timeout_seconds=60,
        agent_timeout_seconds=30,
    )
    assert 2 * worker_lock_seconds(settings) == 620
    old_queued = new_run(new_case())
    old_running = new_run(new_case())
    fresh = new_run(new_case())
    set_run(old_running, status="running")
    make_run_old(old_queued, 621)
    make_run_old(old_running, 621)
    make_run_old(fresh, 619)

    assert asyncio.run(sweep_agent_runs({"settings": settings})) == 2

    for run_id in (old_queued, old_running):
        run = run_row(run_id)
        assert run.status == "stopped"
        assert run.stop_reason == "interrupted"
        assert run.finished_at is not None
    assert run_row(fresh).status == "queued"
    # A run is never resumed, and an ended one makes no memo.
    with Session(engine) as session:
        assert session.query(MemoRow).count() == 0


def test_the_sweep_leaves_ended_runs_alone(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    run_id = new_run(new_case())
    set_run(run_id, status="stopped", stop_reason="timeout")
    make_run_old(run_id, 100000)
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 0
    assert run_row(run_id).stop_reason == "timeout"


def test_the_sweep_threshold_at_the_defaults(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    young = new_run(new_case())
    old = new_run(new_case())
    # 2 x 760 = 1520 seconds.
    make_run_old(young, 1519)
    make_run_old(old, 1521)
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1
    assert run_row(old).stop_reason == "interrupted"
    assert run_row(young).status == "queued"


# ---------- Time limits and settings (R13) ----------


def test_arq_agent_timeout():
    assert arq_agent_timeout(300, 60) == 450
    assert arq_agent_timeout(30, 60) == 180


def test_the_lock_at_the_defaults(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    assert worker_lock_seconds(job_settings()) == 760


def test_the_lock_follows_a_long_agent(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "200")
    # The review's 600 + 200 + 30 + 30 + 120 + 30 = 1,010 s is the longest timeout.
    assert worker_lock_seconds(job_settings(agent_timeout=600)) == 1020


def test_the_worker_has_four_functions_with_their_timeouts():
    functions = worker.worker_functions(job_settings())
    by_name = {}
    for function in functions:
        by_name[function.name] = function
    assert sorted(by_name) == ["index_document", "process_document", "run_agent", "run_review"]
    deadline = worker.ai.settings.read_settings().deadline_seconds
    assert by_name[RUN_AGENT].timeout_s == arq_agent_timeout(300, deadline)
    # A lost run is not run again: the sweep ends it (R17).
    assert by_name[RUN_AGENT].max_tries == 1
    # The review (spec 08b, S6): its own arq timeout, never run twice by arq.
    assert by_name[RUN_REVIEW].timeout_s == arq_review_timeout(300, deadline)
    assert by_name[RUN_REVIEW].max_tries == 1
    # Wrapped so it is counted (spec 11c); the original is __wrapped__.
    assert by_name[RUN_REVIEW].coroutine.__wrapped__ is run_review_job
    assert by_name["process_document"].timeout_s == 570
    assert by_name["index_document"].timeout_s == 750


# Spec 08b, S6: 300 + 60 + 30 + 30 + 4 x 30 + 30 = 570 s at the defaults; 300 s at the
# jobs eval's AGENT_TIMEOUT_SECONDS=30.
def test_arq_review_timeout():
    assert arq_review_timeout(300, 60) == 570
    assert arq_review_timeout(30, 60) == 300


def test_the_review_leaves_the_worker_lock_unchanged_at_the_defaults(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    # The index job's 750 s still wins over the review's 570 s.
    assert worker_lock_seconds(job_settings()) == 760
    assert arq_agent_timeout(300, 60) == 450


# Spec 08b: the lease is one model call, one tool call, one save and a margin; the
# claimed lease is one worker lock.
def test_the_review_lease_and_claim_at_the_defaults(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    assert review_lease_seconds() == 150
    assert review_claim_seconds(job_settings()) == 760
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "10")
    assert review_lease_seconds() == 100


def test_the_worker_sweeps_agent_runs_and_reviews_every_minute():
    coroutines = []
    for cron_job in worker.WorkerSettings.cron_jobs:
        coroutines.append(cron_job.coroutine)
    assert sweep_agent_runs in coroutines
    assert sweep_review_runs in coroutines


@pytest.mark.parametrize("value", ["30", "600", "300", "45.5"])
def test_agent_timeout_inside_the_limits_is_accepted(monkeypatch, value):
    monkeypatch.setenv("AGENT_TIMEOUT_SECONDS", value)
    assert read_job_settings().agent_timeout_seconds == float(value)


def test_agent_timeout_defaults_to_300(monkeypatch):
    monkeypatch.delenv("AGENT_TIMEOUT_SECONDS", raising=False)
    assert read_job_settings().agent_timeout_seconds == 300
    # Existing JobSettings(...) calls without it stay valid.
    settings = JobSettings(
        redis_url="redis://unused", job_timeout_seconds=120, processing_delay_seconds=0
    )
    assert settings.agent_timeout_seconds == 300


@pytest.mark.parametrize("value", ["29", "601", "abc", "", "nan", "inf"])
def test_a_wrong_agent_timeout_gives_a_clear_error(monkeypatch, value):
    monkeypatch.setenv("AGENT_TIMEOUT_SECONDS", value)
    with pytest.raises(SettingsError, match="AGENT_TIMEOUT_SECONDS"):
        read_job_settings()


# The comment block right above a line of .env.example, as one text.
def comment_above(lines: list[str], line: str) -> str:
    position = lines.index(line)
    comment = []
    number = position - 1
    while number >= 0 and lines[number].startswith("#"):
        comment.insert(0, lines[number])
        number = number - 1
    return " ".join(comment)


def test_env_example_documents_the_agent_timeout_and_every_mock_mode():
    lines = ENV_EXAMPLE.read_text().splitlines()
    assert "AGENT_TIMEOUT_SECONDS=300" in lines
    # The comment block right above LLM_MOCK_MODE lists the twenty-one modes (spec 10a, R3).
    comment_text = comment_above(lines, "LLM_MOCK_MODE=normal")
    assert len(MOCK_MODES) == 21
    assert "twenty-one modes" in comment_text
    for mode in MOCK_MODES:
        assert mode in comment_text, mode


# Spec 08b: the comment above AGENT_TIMEOUT_SECONDS says that a review whose worker
# died is resumed by the review sweep.
def test_env_example_says_a_lost_review_is_resumed():
    lines = ENV_EXAMPLE.read_text().splitlines()
    comment_text = comment_above(lines, "AGENT_TIMEOUT_SECONDS=300")
    assert "A review whose worker died is resumed" in comment_text
    assert "review sweep" in comment_text


def test_env_example_says_langsmith_tracing_is_always_off():
    text_of_file = ENV_EXAMPLE.read_text()
    assert "LangSmith tracing is always off" in text_of_file
    assert "Nothing is ever sent to LangSmith" in text_of_file
    # No LangSmith setting is offered as a key to fill in.
    for line in text_of_file.splitlines():
        if not line.startswith("#"):
            assert "LANGSMITH" not in line, line
            assert "LANGCHAIN" not in line, line


# ---------- Spec 07's sweep leaves reviews alone (spec 08b, R11) ----------


def new_queued_review(case_id) -> UUID:
    run_id = new_review_run(case_id)
    set_run(run_id, status="queued", started_at=None)
    return run_id


def add_task(run_id, agent: str, status: str, stop_reason=None) -> None:
    finished_at = None
    if status != "running":
        finished_at = func.now()
    with Session(engine) as session:
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=1,
                status=status,
                stop_reason=stop_reason,
                finished_at=finished_at,
            )
        )
        session.commit()


def task_row(run_id, agent: str) -> AgentTaskRow:
    with Session(engine) as session:
        query = session.query(AgentTaskRow).filter_by(run_id=run_id, agent=agent)
        return query.one()


# A review whose worker died belongs to the review sweep (jobs/review.py), which
# resumes it: spec 07's sweep never touches it, however old.
def test_spec_07s_sweep_leaves_an_old_running_review_and_its_tasks_alone(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    old_review = new_review_run(new_case())
    add_task(old_review, "balance_sheet_analyst", "running")
    make_run_old(old_review, 100000)
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 0

    run = run_row(old_review)
    assert run.status == "running"
    assert run.stop_reason is None
    task = task_row(old_review, "balance_sheet_analyst")
    assert (task.status, task.stop_reason) == ("running", None)
    assert run_end_lines(caplog) == []


def test_the_sweep_leaves_a_fresh_review_and_its_tasks_alone(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    fresh = new_review_run(new_case())
    add_task(fresh, "writer", "running")
    make_run_old(fresh, 1519)

    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 0

    assert run_row(fresh).status == "running"
    task = task_row(fresh, "writer")
    assert task.status == "running"
    assert task.stop_reason is None
    assert task.finished_at is None


def test_spec_07s_sweep_leaves_an_old_queued_review_alone(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    queued = new_queued_review(new_case())
    make_run_old(queued, 100000)
    single = new_run(new_case())
    make_run_old(single, 1521)
    caplog.set_level(logging.INFO, logger="ai.agent")

    # Only the old single run is ended.
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1

    assert run_row(queued).status == "queued"
    assert run_row(single).stop_reason == "interrupted"
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert f"run_id={single} " in lines[0]


def test_the_sweep_line_of_a_single_run_says_kind_single(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    single = new_run(new_case())
    make_run_old(single, 1521)
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert lines[0].endswith("kind=single stopped_agent=None")


# Spec 09b (R21, n5): JUDGE_SELF_PREFERENCE_MODELS is documented but left out of .env.
def test_env_example_documents_the_self_preference_models_left_out():
    lines = ENV_EXAMPLE.read_text().splitlines()
    assert "# JUDGE_SELF_PREFERENCE_MODELS=" in lines
    for line in lines:
        assert not line.startswith("JUDGE_SELF_PREFERENCE_MODELS"), line
    comment_text = comment_above(lines, "# JUDGE_SELF_PREFERENCE_MODELS=")
    assert "Ollama only, for the judge's self-preference test;" in comment_text
    assert "two model names separated by a comma" in comment_text
    assert "Leave it out of .env" in comment_text
