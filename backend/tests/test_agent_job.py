"""The agent job, its time limits and the sweep of lost runs (spec 07, R13 and R17;
spec 08a, R13 and R14: the review job in the worker and the sweep of lost reviews)."""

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
from jobs.review import run_review_job
from jobs.settings import JobSettings, SettingsError, read_job_settings
from jobs.time_limits import arq_agent_timeout, worker_lock_seconds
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
    # The jobs eval's settings: 2 x (max(130, 210, 180) + 10) = 440 seconds.
    settings = JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=10,
        processing_delay_seconds=0,
        index_timeout_seconds=60,
        agent_timeout_seconds=30,
    )
    assert 2 * worker_lock_seconds(settings) == 440
    old_queued = new_run(new_case())
    old_running = new_run(new_case())
    fresh = new_run(new_case())
    set_run(old_running, status="running")
    make_run_old(old_queued, 441)
    make_run_old(old_running, 441)
    make_run_old(fresh, 439)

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
    # 600 + 200 + 30 + 30 + 30 = 890 is longer than the index job's 750.
    assert worker_lock_seconds(job_settings(agent_timeout=600)) == 900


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
    # The review (spec 08a, R13): the agent's own time limit, never run twice.
    assert by_name[RUN_REVIEW].timeout_s == arq_agent_timeout(300, deadline)
    assert by_name[RUN_REVIEW].max_tries == 1
    assert by_name[RUN_REVIEW].coroutine is run_review_job
    assert by_name["process_document"].timeout_s == 570
    assert by_name["index_document"].timeout_s == 750


def test_the_review_leaves_the_worker_lock_unchanged(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    assert worker_lock_seconds(job_settings()) == 760
    assert arq_agent_timeout(300, 60) == 450


def test_the_worker_sweeps_agent_runs_every_minute():
    names = []
    for cron_job in worker.WorkerSettings.cron_jobs:
        names.append(cron_job.coroutine.__name__)
    assert "sweep_agent_runs" in names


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
    # The comment block right above LLM_MOCK_MODE lists the seventeen modes.
    comment_text = comment_above(lines, "LLM_MOCK_MODE=normal")
    assert len(MOCK_MODES) == 17
    assert "seventeen modes" in comment_text
    for mode in MOCK_MODES:
        assert mode in comment_text, mode


def test_env_example_says_langsmith_tracing_is_always_off():
    text_of_file = ENV_EXAMPLE.read_text()
    assert "LangSmith tracing is always off" in text_of_file
    assert "Nothing is ever sent to LangSmith" in text_of_file
    # No LangSmith setting is offered as a key to fill in.
    for line in text_of_file.splitlines():
        if not line.startswith("#"):
            assert "LANGSMITH" not in line, line
            assert "LANGCHAIN" not in line, line


# ---------- The sweep of lost reviews (spec 08a, R14) ----------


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


def test_the_sweep_ends_an_old_review_and_its_running_tasks(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    old_review = new_review_run(new_case())
    add_task(old_review, "balance_sheet_analyst", "running")
    add_task(old_review, "cash_flow_analyst", "completed", "completed")
    set_run(old_review, steps_used=4, tokens_in=120, tokens_out=30)
    make_run_old(old_review, 1521)
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1

    run = run_row(old_review)
    assert run.status == "stopped"
    assert run.stop_reason == "interrupted"
    assert run.finished_at is not None
    running = task_row(old_review, "balance_sheet_analyst")
    assert running.status == "stopped"
    assert running.stop_reason == "interrupted"
    assert running.finished_at is not None
    # A task that had ended keeps its end.
    done = task_row(old_review, "cash_flow_analyst")
    assert (done.status, done.stop_reason) == ("completed", "completed")

    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert f"run_id={old_review}" in lines[0]
    assert "stop_reason=interrupted" in lines[0]
    assert "steps=4 " in lines[0]
    assert "tokens_in=120 tokens_out=30" in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None")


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


def test_the_sweep_ends_an_old_queued_review(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    queued = new_queued_review(new_case())
    make_run_old(queued, 1521)
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1
    assert run_row(queued).stop_reason == "interrupted"
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert lines[0].endswith("kind=review stopped_agent=None")


def test_the_sweep_line_of_a_single_run_says_kind_single(monkeypatch, caplog):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    single = new_run(new_case())
    make_run_old(single, 1521)
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert asyncio.run(sweep_agent_runs({"settings": job_settings()})) == 1
    lines = run_end_lines(caplog)
    assert len(lines) == 1
    assert lines[0].endswith("kind=single stopped_agent=None")
