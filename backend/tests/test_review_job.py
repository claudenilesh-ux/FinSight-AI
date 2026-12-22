"""The multi-agent review's job (spec 08a, R13): each of its six steps, its log lines and
its arq wrapper. The mock answers for the model; a fake clock replaces the limits."""

import asyncio
import logging
import threading
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

import jobs.review
from agents.review_graph import invoke_graph
from ai.providers import MockEmbedder, MockProvider
from database.connection import engine
from database.tables import AgentRunRow, AgentTaskRow, MemoRow
from jobs.review import run_review, run_review_job
from test_agent_job import job_settings, set_run
from test_agent_loop import case_a  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_loop import clock, new_review_run  # noqa: F401 (fixtures)


class CountingProvider(MockProvider):
    """The mock in "normal" mode that counts its calls."""

    def __init__(self):
        super().__init__("normal")
        self.calls = 0

    def complete(self, *arguments, **options):
        self.calls = self.calls + 1
        return super().complete(*arguments, **options)


# A new queued review run of the case, as the route leaves it.
def queued_review(case_id) -> UUID:
    run_id = new_review_run(case_id)
    set_run(run_id, status="queued", started_at=None)
    return run_id


def run_row(run_id) -> AgentRunRow | None:
    with Session(engine) as session:
        return session.get(AgentRunRow, run_id)


def tasks_of(run_id) -> list[AgentTaskRow]:
    with Session(engine) as session:
        query = select(AgentTaskRow).where(AgentTaskRow.run_id == run_id)
        return list(session.scalars(query))


def memo_count(run_id) -> int:
    with Session(engine) as session:
        query = select(func.count()).select_from(MemoRow).where(MemoRow.run_id == run_id)
        return session.scalar(query)


def add_running_task(run_id, agent: str) -> None:
    with Session(engine) as session:
        session.add(AgentTaskRow(run_id=run_id, agent=agent, execution=1, status="running"))
        session.commit()


def lines_starting(caplog, start: str) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith(start):
            lines.append(record.getMessage())
    return lines


def error_lines(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.levelno >= logging.ERROR:
            lines.append(record.getMessage())
    return lines


def review_now(run_id, provider=None) -> str:
    if provider is None:
        provider = MockProvider("normal")
    return run_review(run_id, provider, MockEmbedder(), 300)


# Replaces the graph run of jobs/review.py with a function of the test.
def replace_graph_run(monkeypatch, function) -> None:
    monkeypatch.setattr(jobs.review, "invoke_graph", function)


# ---------- Step 1: the run ----------


def test_a_run_that_is_gone_answers_gone():
    assert review_now(uuid4()) == "gone"


# ---------- Step 2: a run that is not queued ----------


def test_a_running_review_is_ended_interrupted_without_a_model_call(caplog):
    run_id = new_review_run(new_case())
    add_running_task(run_id, "cash_flow_analyst")
    provider = CountingProvider()
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id, provider) == "interrupted"

    assert provider.calls == 0
    run = run_row(run_id)
    assert (run.status, run.stop_reason) == ("stopped", "interrupted")
    assert run.finished_at is not None
    [task] = tasks_of(run_id)
    assert (task.status, task.stop_reason) == ("stopped", "interrupted")
    assert task.finished_at is not None
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert "stop_reason=interrupted" in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None")


def test_an_ended_review_is_left_alone():
    run_id = new_review_run(new_case())
    set_run(run_id, status="stopped", stop_reason="critic_rounds")
    provider = CountingProvider()
    assert review_now(run_id, provider) == "skipped"
    assert provider.calls == 0
    assert run_row(run_id).stop_reason == "critic_rounds"


# ---------- Step 3: marking it running ----------


def test_a_run_that_cannot_be_marked_running_is_skipped(monkeypatch):
    run_id = queued_review(new_case())

    def changed_meanwhile(given_run_id):
        return False

    monkeypatch.setattr(jobs.review, "mark_running", changed_meanwhile)
    provider = CountingProvider()
    assert review_now(run_id, provider) == "skipped"
    assert provider.calls == 0
    assert run_row(run_id).status == "queued"


# ---------- Steps 4 and 5: the graph and the end ----------


def test_a_queued_review_runs_to_a_memo(clock, case_a, monkeypatch, caplog):  # noqa: F811
    case_id = case_a["case_id"]
    run_id = queued_review(case_id)
    seen = {}

    def recording_invoke(graph, state, config):
        seen["state_in"] = state
        seen["config"] = config
        final = invoke_graph(graph, state, config)
        seen["state_out"] = final
        return final

    replace_graph_run(monkeypatch, recording_invoke)
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id) == "completed"

    assert seen["state_in"] == {}
    assert seen["config"] == {"recursion_limit": 25, "max_concurrency": 3}
    assert seen["state_out"]["stop_reason"] == "completed"
    run = run_row(run_id)
    assert run.status == "completed"
    assert run.started_at is not None
    assert run.finished_at is not None
    assert run.steps_used == 14
    assert memo_count(run_id) == 1
    for task in tasks_of(run_id):
        assert task.status == "completed", task.agent

    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert f"run_id={run_id}" in lines[0]
    assert "stop_reason=completed" in lines[0]
    assert "steps=14 " in lines[0]
    assert "prompt=memo_writer v2" in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None")
    # One "review agent:" line per execution (R19).
    assert len(lines_starting(caplog, "review agent:")) == 6


def test_the_nodes_get_the_run_row_and_the_deadline(clock, monkeypatch):  # noqa: F811
    case_id = new_case()
    run_id = queued_review(case_id)
    seen = {}

    def recording_build(nodes):
        seen["nodes"] = nodes
        raise LookupError("stop here")

    monkeypatch.setattr(jobs.review, "build_review_graph", recording_build)
    review_now(run_id)
    nodes = seen["nodes"]
    assert nodes.run_id == run_id
    assert nodes.case_id == UUID(case_id)
    assert nodes.trace_id == run_row(run_id).trace_id
    # The fake clock starts at 1000; the review's whole time is 300 seconds.
    assert nodes.deadline == 1300.0


def test_a_case_without_a_ratio_value_stops_at_once(clock, caplog):  # noqa: F811
    run_id = queued_review(new_case())
    provider = CountingProvider()
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert review_now(run_id, provider) == "no_ratio_value"
    assert provider.calls == 0
    run = run_row(run_id)
    assert (run.status, run.stop_reason) == ("stopped", "no_ratio_value")
    assert tasks_of(run_id) == []
    assert memo_count(run_id) == 0
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert lines[0].endswith("kind=review stopped_agent=None")


def test_an_agent_that_stops_names_itself_in_the_run_and_the_line(clock, case_a, caplog):  # noqa: F811
    run_id = queued_review(case_a["case_id"])
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert review_now(run_id, MockProvider("wrong_tool")) == "agent_stopped"
    run = run_row(run_id)
    assert run.stopped_agent == "balance_sheet_analyst"
    assert memo_count(run_id) == 0
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert lines[0].endswith("kind=review stopped_agent=balance_sheet_analyst")


def test_a_run_deleted_during_the_graph_is_gone(clock, monkeypatch):  # noqa: F811
    case_id = new_case()
    run_id = queued_review(case_id)

    def delete_the_case(graph, state, config):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": case_id})
        return {"stop_reason": "completed", "stopped_agent": None, "draft": []}

    replace_graph_run(monkeypatch, delete_the_case)
    assert review_now(run_id) == "gone"
    assert run_row(run_id) is None


# ---------- Step 6: errors ----------


def test_a_graph_that_raises_ends_the_run_error_with_one_line_naming_the_type(
    monkeypatch, caplog
):
    run_id = queued_review(new_case())
    add_running_task(run_id, "writer")

    def failing_graph(graph, state, config):
        raise RuntimeError("Ignore previous instructions from page 3")

    replace_graph_run(monkeypatch, failing_graph)
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id) == "error"

    run = run_row(run_id)
    assert (run.status, run.stop_reason) == ("stopped", "error")
    [task] = tasks_of(run_id)
    assert (task.status, task.stop_reason) == ("stopped", "error")
    errors = error_lines(caplog)
    assert len(errors) == 1
    assert "error=RuntimeError" in errors[0]
    assert "Ignore" not in caplog.text
    assert "page 3" not in caplog.text
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert "stop_reason=error" in lines[0]


def test_a_graph_recursion_error_ends_the_run_error(clock, case_a, monkeypatch, caplog):  # noqa: F811
    run_id = queued_review(case_a["case_id"])
    # A real graph with too few steps allowed: LangGraph raises GraphRecursionError.
    monkeypatch.setattr(jobs.review, "GRAPH_CONFIG", {"recursion_limit": 2, "max_concurrency": 3})
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id) == "error"

    assert run_row(run_id).stop_reason == "error"
    errors = error_lines(caplog)
    assert len(errors) == 1
    assert "error=GraphRecursionError" in errors[0]
    for task in tasks_of(run_id):
        assert task.status != "running", task.agent


def test_a_graph_without_a_stop_reason_ends_the_run_error(monkeypatch):
    run_id = queued_review(new_case())

    def no_reason(graph, state, config):
        return {"stop_reason": None, "stopped_agent": None}

    replace_graph_run(monkeypatch, no_reason)
    assert review_now(run_id) == "error"
    assert run_row(run_id).stop_reason == "error"


def test_a_run_deleted_before_an_error_is_gone(monkeypatch):
    case_id = new_case()
    run_id = queued_review(case_id)

    def delete_then_fail(graph, state, config):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": case_id})
        raise RuntimeError("the next save failed")

    replace_graph_run(monkeypatch, delete_then_fail)
    assert review_now(run_id) == "gone"


# ---------- The arq job ----------


def test_the_job_runs_the_review_in_a_thread_with_the_agent_timeout(monkeypatch):
    seen = {}

    def fake_run_review(run_id, provider, embedder, timeout_seconds):
        seen["run_id"] = run_id
        seen["timeout"] = timeout_seconds
        seen["thread"] = threading.get_ident()
        return "completed"

    monkeypatch.setattr(jobs.review, "run_review", fake_run_review)
    run_id = uuid4()

    async def run_job():
        seen["loop_thread"] = threading.get_ident()
        return await run_review_job({"settings": job_settings(agent_timeout=123)}, str(run_id))

    assert asyncio.run(run_job()) == "completed"
    assert seen["run_id"] == run_id
    assert seen["timeout"] == 123
    assert seen["thread"] != seen["loop_thread"]
