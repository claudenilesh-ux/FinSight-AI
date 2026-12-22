"""The agent job, its time limits and the sweep of lost runs (spec 07, R13 and R17)."""

import asyncio
import logging
import threading
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

import jobs.agent
import worker
from agents.loop import STOP_MESSAGES
from ai.settings import MOCK_MODES
from database.connection import engine
from database.tables import AgentRunRow, MemoRow
from jobs.agent import run_agent_job, sweep_agent_runs
from jobs.queue import RUN_AGENT
from jobs.settings import JobSettings, SettingsError, read_job_settings
from jobs.time_limits import arq_agent_timeout, worker_lock_seconds
from test_agent_loop import case_a, clock, new_run  # noqa: F401 (fixtures)
from test_documents import new_case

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


def test_the_worker_has_three_functions_with_their_timeouts():
    functions = worker.worker_functions(job_settings())
    by_name = {}
    for function in functions:
        by_name[function.name] = function
    assert sorted(by_name) == ["index_document", "process_document", "run_agent"]
    deadline = worker.ai.settings.read_settings().deadline_seconds
    assert by_name[RUN_AGENT].timeout_s == arq_agent_timeout(300, deadline)
    # A lost run is not run again: the sweep ends it (R17).
    assert by_name[RUN_AGENT].max_tries == 1
    assert by_name["process_document"].timeout_s == 570
    assert by_name["index_document"].timeout_s == 750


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


def test_env_example_documents_the_agent_timeout_and_every_mock_mode():
    lines = ENV_EXAMPLE.read_text().splitlines()
    assert "AGENT_TIMEOUT_SECONDS=300" in lines
    # The comment block right above LLM_MOCK_MODE lists the fourteen modes.
    position = lines.index("LLM_MOCK_MODE=normal")
    comment = []
    number = position - 1
    while number >= 0 and lines[number].startswith("#"):
        comment.insert(0, lines[number])
        number = number - 1
    comment_text = " ".join(comment)
    assert len(MOCK_MODES) == 14
    for mode in MOCK_MODES:
        assert mode in comment_text, mode
