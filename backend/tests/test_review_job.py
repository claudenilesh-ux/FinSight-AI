"""The multi-agent review's job (spec 08a, R13; spec 08b, R8 to R10 and R15): the first
job, the resume job, the end, the lease, its log lines and its arq wrapper. The mock
answers for the model; a fake clock replaces the limits."""

import asyncio
import logging
import threading
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

import agents.review_graph
import agents.review_loop
import jobs.review
from agents.review_checkpoints import GuardedSaver, open_checkpointer
from agents.review_graph import ReviewNodes, build_review_graph, invoke_graph, read_saved_state
from agents.review_store import Lease, end_review_run
from ai.providers import MockEmbedder, MockProvider
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow, DocumentRow, MemoRow, PageRow
from jobs.queue import FakeQueue
from jobs.review import claim_lost_reviews, graph_config, run_review, run_review_job
from routes.cases import analyse_case
from test_review_checkpoints import all_rows
from test_review_graph import memos_of
from test_review_isolation import Killed
from test_review_lease import LEASE_SECONDS, change_token, leased_run, set_lease_until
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


# The run's columns that a job must not change, as one tuple.
def row_values(run_id) -> tuple:
    run = run_row(run_id)
    return (
        run.status,
        run.stop_reason,
        run.lease_token,
        run.lease_until,
        run.resumes,
        run.claims,
        run.status_changed_at,
        run.finished_at,
    )


# A review clock that gives "first" at its first call and "later" at every later one.
class MovingClock:
    def __init__(self, first: float, later: float):
        self.first = first
        self.later = later
        self.calls = 0

    def now(self) -> float:
        self.calls = self.calls + 1
        if self.calls == 1:
            return self.first
        return self.later


def use_moving_clock(monkeypatch, later: float) -> MovingClock:
    clock = MovingClock(1000.0, later)
    monkeypatch.setattr(agents.review_loop, "now", clock.now)
    return clock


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


# Spec 08b, R8 (2): a running run belongs to whoever holds its lease. A first job that
# finds it running changes nothing (08a ended it "interrupted").
def test_a_first_job_leaves_a_running_review_alone(caplog):
    run_id = new_review_run(new_case())
    add_running_task(run_id, "cash_flow_analyst")
    before = row_values(run_id)
    provider = CountingProvider()
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id, provider) == "not_mine"

    assert provider.calls == 0
    assert row_values(run_id) == before
    [task] = tasks_of(run_id)
    assert (task.status, task.stop_reason) == ("running", None)
    assert lines_starting(caplog, "agent run:") == []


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

    def changed_meanwhile(given_run_id, lease_seconds):
        return None

    monkeypatch.setattr(jobs.review, "mark_review_running", changed_meanwhile)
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

    # Spec 08b: the initial state is only the case id; the thread is the run id.
    assert seen["state_in"] == {"case_id": str(case_id)}
    assert seen["config"] == {
        "configurable": {"thread_id": str(run_id)},
        "recursion_limit": 25,
        "max_concurrency": 3,
    }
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
    assert "prompt=memo_writer v3" in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None resumes=0")
    # One "review agent:" line per execution (R19).
    assert len(lines_starting(caplog, "review agent:")) == 6


def test_the_nodes_get_the_run_row_and_the_deadline(monkeypatch):
    case_id = new_case()
    run_id = queued_review(case_id)
    # S6: the clock moves during the work before the graph (1000 at the job's first
    # statement, 1200 at every later call). The deadline counts from the job's start.
    use_moving_clock(monkeypatch, 1200.0)
    seen = {}

    def recording_build(nodes, checkpointer):
        seen["nodes"] = nodes
        seen["checkpointer"] = checkpointer
        raise LookupError("stop here")

    monkeypatch.setattr(jobs.review, "build_review_graph", recording_build)
    review_now(run_id)
    nodes = seen["nodes"]
    assert nodes.run_id == run_id
    assert nodes.case_id == UUID(case_id)
    assert nodes.trace_id == run_row(run_id).trace_id
    # Job start 1000 + the review's 300 seconds.
    assert nodes.deadline == 1300.0
    # The job's lease reaches the nodes and the checkpointer.
    assert nodes.lease.run_id == run_id
    assert nodes.lease.token == run_row(run_id).lease_token
    assert isinstance(seen["checkpointer"], GuardedSaver)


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
    assert lines[0].endswith("kind=review stopped_agent=None resumes=0")


def test_an_agent_that_stops_names_itself_in_the_run_and_the_line(clock, case_a, caplog):  # noqa: F811
    run_id = queued_review(case_a["case_id"])
    caplog.set_level(logging.INFO, logger="ai.agent")
    assert review_now(run_id, MockProvider("wrong_tool")) == "agent_stopped"
    run = run_row(run_id)
    assert run.stopped_agent == "balance_sheet_analyst"
    assert memo_count(run_id) == 0
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert lines[0].endswith("kind=review stopped_agent=balance_sheet_analyst resumes=0")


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
    def short_config(given_run_id):
        config = graph_config(given_run_id)
        config["recursion_limit"] = 2
        return config

    monkeypatch.setattr(jobs.review, "graph_config", short_config)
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

    def fake_run_review(run_id, provider, embedder, timeout_seconds, claim=None):
        seen["run_id"] = run_id
        seen["timeout"] = timeout_seconds
        seen["claim"] = claim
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
    # A first job has no claim number.
    assert seen["claim"] is None
    assert seen["thread"] != seen["loop_thread"]


# Spec 08b, R8: a resume job passes its claim number (an int) unchanged; never a token.
def test_the_resume_job_passes_its_claim_number(monkeypatch):
    seen = {}

    def fake_run_review(run_id, provider, embedder, timeout_seconds, claim=None):
        seen["arguments"] = (run_id, timeout_seconds, claim)
        return "completed"

    monkeypatch.setattr(jobs.review, "run_review", fake_run_review)
    run_id = uuid4()
    settings = {"settings": job_settings(agent_timeout=300)}
    assert asyncio.run(run_review_job(settings, str(run_id), 2)) == "completed"
    assert seen["arguments"] == (run_id, 300, 2)


# ====================================================================================
# Spec 08b: the resume job (R9), the end with a lease (R10) and the log lines (R15).
# ====================================================================================


# A review provider that counts its calls per prompt name and can "kill the worker"
# (raise Killed, which "except Exception" does not catch) at the n-th call of a prompt.
class PromptCounter(MockProvider):
    def __init__(self, mode: str = "normal", kill_at: tuple | None = None, action=None):
        super().__init__(mode)
        self.calls = {}
        # (prompt name, call number): raise Killed there.
        self.kill_at = kill_at
        # (prompt name, call number, function): run the function before that call.
        self.action = action

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        name = prompt_name(prompt)
        count = self.calls.get(name, 0) + 1
        self.calls[name] = count
        if self.kill_at == (name, count):
            raise Killed()
        if self.action is not None and self.action[0] == name and self.action[1] == count:
            self.action[2]()
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)

    def total(self) -> int:
        total = 0
        for name in self.calls:
            total = total + self.calls[name]
        return total


# "# cash_flow_analyst v1 ..." -> "cash_flow_analyst"
def prompt_name(prompt: str) -> str:
    first_line = prompt.splitlines()[0]
    return first_line.split()[1]


# The sweep's claim of the run (its lease made expired first). Returns the claim number.
def claim_now(run_id) -> int:
    set_lease_until(run_id, -1)
    queue = FakeQueue()
    claim_lost_reviews(job_settings(), queue)
    claims = []
    for claimed_run_id, claim in queue.enqueued_resumes:
        if claimed_run_id == run_id:
            claims.append(claim)
    # Setup check: the run was claimed once.
    assert len(claims) == 1, queue.enqueued_resumes
    return claims[0]


def resume_now(run_id, claim: int, provider=None) -> str:
    if provider is None:
        provider = MockProvider("normal")
    return run_review(run_id, provider, MockEmbedder(), 300, claim=claim)


# The run's lease as a job would hold it: its token read from the row.
def lease_of(run_id) -> Lease:
    return Lease(run_id=run_id, token=run_row(run_id).lease_token, seconds=LEASE_SECONDS)


# Writes a saved state into the run's thread with graph.update_state, as the S3 tests
# of the spec do. The run must hold a valid lease.
def write_saved_state(run_id, case_id, values: dict) -> None:
    lease = lease_of(run_id)
    with open_checkpointer(lease) as saver:
        nodes = ReviewNodes(
            MockProvider(), MockEmbedder(), run_id, case_id, 1300.0, "trace", lease=lease
        )
        graph = build_review_graph(nodes, saver)
        graph.update_state(graph_config(run_id), values)


def saved_snapshot(run_id, case_id):
    lease = lease_of(run_id)
    with open_checkpointer(lease) as saver:
        nodes = ReviewNodes(
            MockProvider(), MockEmbedder(), run_id, case_id, 1300.0, "trace", lease=lease
        )
        graph = build_review_graph(nodes, saver)
        return read_saved_state(graph, graph_config(run_id))


class KillAtSecondPut(GuardedSaver):
    """A checkpointer whose worker "dies" at its second put: only the input is saved."""

    def __init__(self, conn, lease):
        super().__init__(conn, lease)
        self.puts = 0

    def put(self, config, checkpoint, metadata, new_versions):
        self.puts = self.puts + 1
        if self.puts == 2:
            raise Killed()
        return super().put(config, checkpoint, metadata, new_versions)


@contextmanager
def checkpointer_killed_at_second_put(lease):
    with open_checkpointer(lease) as saver:
        yield KillAtSecondPut(saver.conn, lease)


# A running review run of the case with an expired lease, claimed by the sweep.
# Returns the run id and the claim number.
def claimed_review(case_id) -> tuple[UUID, int]:
    run_id, token = leased_run(case_id, seconds_left=-1)
    return run_id, claim_now(run_id)


def add_task(run_id, agent: str, execution: int, status: str, steps: int = 0) -> None:
    stop_reason = None
    finished_at = None
    if status != "running":
        stop_reason = status
        finished_at = func.now()
    with Session(engine) as session:
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
                status=status,
                stop_reason=stop_reason,
                finished_at=finished_at,
                steps_used=steps,
                tokens_in=10 * steps,
                tokens_out=2 * steps,
            )
        )
        session.commit()


def task_states(run_id) -> list[tuple]:
    states = []
    for task in tasks_of(run_id):
        states.append(
            (
                task.agent,
                task.execution,
                task.status,
                task.stop_reason,
                task.steps_used,
                task.tokens_in,
                task.tokens_out,
            )
        )
    states.sort()
    return states


def step_count(run_id) -> int:
    with Session(engine) as session:
        query = select(func.count()).select_from(AgentStepRow).where(AgentStepRow.run_id == run_id)
        return session.scalar(query)


def messages_at_or_above(caplog, level) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.levelno >= level:
            lines.append(record.getMessage())
    return lines


# Counts the calls of the review's tool runner (S3: no tool may run).
def count_tool_calls(monkeypatch) -> list:
    calls = []
    real = agents.review_loop.run_review_tool

    def counting(*arguments, **options):
        calls.append(1)
        return real(*arguments, **options)

    monkeypatch.setattr(agents.review_loop, "run_review_tool", counting)
    return calls


# The memo sections of an uninterrupted "normal" review of the case.
def normal_memo(case_id) -> list:
    run_id = queued_review(case_id)
    assert review_now(run_id) == "completed"
    [sections] = memos_of(run_id)
    return sections


# ---------- R9 (1) to (3): may the resume job work on the run? ----------


def test_a_resume_of_a_run_that_is_gone_answers_gone():
    assert resume_now(uuid4(), 1) == "gone"


@pytest.mark.parametrize("status", ["queued", "stopped"])
def test_a_resume_of_a_run_that_is_not_running_is_skipped(status):
    run_id = new_review_run(new_case())
    if status == "queued":
        set_run(run_id, status="queued", started_at=None)
    else:
        set_run(run_id, status="stopped", stop_reason="critic_rounds")
    provider = PromptCounter()
    assert resume_now(run_id, 1, provider) == "skipped"
    assert provider.total() == 0
    assert run_row(run_id).status == status


def test_a_resume_with_another_claim_number_is_not_mine():
    run_id, claim = claimed_review(new_case())
    before = row_values(run_id)
    provider = PromptCounter()
    assert resume_now(run_id, claim + 1, provider) == "not_mine"
    assert provider.total() == 0
    assert row_values(run_id) == before


# ---------- R9 (4): counting the resume ----------


def test_a_resume_of_a_run_resumed_twice_ends_it_interrupted(caplog):
    run_id, claim = claimed_review(new_case())
    set_run(run_id, resumes=2)
    add_task(run_id, "writer", 1, "running", steps=1)
    # Setup check: the thread has a checkpoint.
    write_saved_state(run_id, run_row(run_id).case_id, {"rounds": 0})
    assert all_rows(run_id)[0] >= 1
    provider = PromptCounter()
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert resume_now(run_id, claim, provider) == "interrupted"

    assert provider.total() == 0
    run = run_row(run_id)
    assert (run.status, run.stop_reason, run.resumes) == ("stopped", "interrupted", 2)
    assert run.lease_until is None
    assert all_rows(run_id) == (0, 0, 0)
    assert task_states(run_id) == [("writer", 1, "stopped", "interrupted", 1, 10, 2)]
    lines = lines_starting(caplog, "agent run:")
    assert len(lines) == 1
    assert lines[0].endswith("kind=review stopped_agent=None resumes=2")
    agent_lines = lines_starting(caplog, "review agent:")
    assert len(agent_lines) == 1
    assert "agent=writer execution=1 status=stopped stop_reason=interrupted steps=1" in agent_lines[0]
    assert lines_starting(caplog, "review resumed:") == []


# M2: the row changes between the claim check (3) and the count (4).
def change_before_count(monkeypatch, change) -> None:
    real_count_resume = jobs.review.count_resume

    def changing_count_resume(run_id, claim, lease_seconds):
        change(run_id)
        return real_count_resume(run_id, claim, lease_seconds)

    monkeypatch.setattr(jobs.review, "count_resume", changing_count_resume)


def test_a_run_deleted_before_the_count_is_gone(monkeypatch):
    case_id = new_case()
    run_id, claim = claimed_review(case_id)

    def delete_the_case(given_run_id):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": case_id})

    change_before_count(monkeypatch, delete_the_case)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "gone"
    assert provider.total() == 0


def test_a_run_ended_before_the_count_is_skipped(monkeypatch):
    run_id, claim = claimed_review(new_case())

    def end_the_run(given_run_id):
        set_run(given_run_id, status="stopped", stop_reason="interrupted", lease_until=None)

    change_before_count(monkeypatch, end_the_run)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "skipped"
    assert provider.total() == 0
    assert run_row(run_id).resumes == 0


def test_a_run_claimed_again_before_the_count_is_not_mine(monkeypatch):
    run_id, claim = claimed_review(new_case())

    def claim_again(given_run_id):
        set_run(given_run_id, claims=claim + 1)

    change_before_count(monkeypatch, claim_again)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "not_mine"
    assert provider.total() == 0
    run = run_row(run_id)
    assert (run.status, run.resumes) == ("running", 0)


# R9 (4), (5) and M15: the resume is counted, the running tasks end "interrupted" (the
# finished ones are left alone), and their lines come in REVIEW_AGENTS order, then by
# execution. The case has no ratio value, so the fresh graph stops at the supervisor.
def test_the_resume_is_counted_and_ends_the_running_tasks_in_order(clock, caplog):  # noqa: F811
    run_id, claim = claimed_review(new_case())
    add_task(run_id, "writer", 2, "running", steps=2)
    add_task(run_id, "balance_sheet_analyst", 1, "running", steps=1)
    add_task(run_id, "writer", 1, "running", steps=3)
    add_task(run_id, "profit_and_loss_analyst", 1, "completed", steps=3)
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert resume_now(run_id, claim) == "no_ratio_value"

    assert run_row(run_id).resumes == 1
    assert task_states(run_id) == [
        ("balance_sheet_analyst", 1, "stopped", "interrupted", 1, 10, 2),
        ("profit_and_loss_analyst", 1, "completed", "completed", 3, 30, 6),
        ("writer", 1, "stopped", "interrupted", 3, 30, 6),
        ("writer", 2, "stopped", "interrupted", 2, 20, 4),
    ]
    [resumed] = lines_starting(caplog, "review resumed:")
    assert f"run_id={run_id} " in resumed
    assert resumed.endswith(" resume=1 interrupted_tasks=3")
    agent_lines = lines_starting(caplog, "review agent:")
    order = []
    for line in agent_lines:
        for agent in ["balance_sheet_analyst", "writer"]:
            if f"agent={agent} " in line:
                execution = line.split("execution=")[1].split()[0]
                order.append((agent, int(execution)))
        assert "status=stopped stop_reason=interrupted" in line
        assert line.endswith("seconds=0.0")
    assert order == [("balance_sheet_analyst", 1), ("writer", 1), ("writer", 2)]
    assert "steps=3 tokens_in=30 tokens_out=6 seconds=0.0" in agent_lines[1]
    [end_line] = lines_starting(caplog, "agent run:")
    assert end_line.endswith("kind=review stopped_agent=None resumes=1")


# ---------- R9 (7): the saved state and the case check (S3) ----------


def run_a_case_check(monkeypatch, caplog, case_id, values: dict) -> UUID:
    run_id, token = leased_run(case_id, seconds_left=10)
    write_saved_state(run_id, case_id, values)
    claim = claim_now(run_id)
    # Setup check: the thread has a checkpoint now.
    assert all_rows(run_id)[0] >= 1
    tool_calls = count_tool_calls(monkeypatch)
    provider = PromptCounter()
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert resume_now(run_id, claim, provider) == "error"

    assert provider.total() == 0
    assert tool_calls == []
    assert tasks_of(run_id) == []
    assert all_rows(run_id) == (0, 0, 0)
    run = run_row(run_id)
    assert (run.status, run.stop_reason) == ("stopped", "error")
    failed = lines_starting(caplog, "review case check failed:")
    assert failed == [f"review case check failed: run_id={run_id} trace_id={run.trace_id}"]
    assert messages_at_or_above(caplog, logging.ERROR) == failed
    return run_id


def test_a_checkpoint_of_another_case_stops_the_resume(clock, case_a, monkeypatch, caplog):  # noqa: F811
    other_case = new_case()
    run_a_case_check(monkeypatch, caplog, case_a["case_id"], {"case_id": str(other_case)})


def test_a_checkpoint_without_a_case_id_stops_the_resume(clock, case_a, monkeypatch, caplog):  # noqa: F811
    run_a_case_check(monkeypatch, caplog, case_a["case_id"], {"rounds": 0})


# Minor 5: an input-only checkpoint (step -1) is "no checkpoint", but its case id is
# still checked.
def test_an_input_only_checkpoint_of_another_case_stops_the_resume(
    clock, case_a, monkeypatch, caplog  # noqa: F811
):
    case_id = case_a["case_id"]
    run_id, token = leased_run(case_id, seconds_left=10)
    lease = lease_of(run_id)
    other_case = str(new_case())
    with checkpointer_killed_at_second_put(lease) as saver:
        nodes = ReviewNodes(
            MockProvider(), MockEmbedder(), run_id, case_id, 1300.0, "trace", lease=lease
        )
        graph = build_review_graph(nodes, saver)
        with pytest.raises(Killed):
            invoke_graph(graph, {"case_id": other_case}, graph_config(run_id))
    # Setup check: only the input was saved.
    saved = saved_snapshot(run_id, case_id)
    assert saved.metadata["step"] == -1
    assert saved.values["case_id"] == other_case
    claim = claim_now(run_id)
    provider = PromptCounter()
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert resume_now(run_id, claim, provider) == "error"

    assert provider.total() == 0
    assert len(lines_starting(caplog, "review case check failed:")) == 1
    assert all_rows(run_id) == (0, 0, 0)


def test_a_resume_without_a_checkpoint_runs_the_whole_graph(clock, case_a):  # noqa: F811
    run_id, claim = claimed_review(case_a["case_id"])
    # Setup check: nothing saved.
    assert all_rows(run_id) == (0, 0, 0)
    provider = PromptCounter()

    assert resume_now(run_id, claim, provider) == "completed"

    run = run_row(run_id)
    assert (run.steps_used, run.resumes) == (14, 1)
    assert memo_count(run_id) == 1
    assert all_rows(run_id) == (0, 0, 0)


# M3: a first job killed after the input checkpoint and before the first superstep's
# leaves an input-only checkpoint; the resume runs the whole graph once.
def test_an_input_only_checkpoint_is_resumed_from_the_start(clock, case_a, monkeypatch):  # noqa: F811
    case_id = case_a["case_id"]
    expected_memo = normal_memo(case_id)
    run_id = queued_review(case_id)
    monkeypatch.setattr(jobs.review, "open_checkpointer", checkpointer_killed_at_second_put)
    with pytest.raises(Killed):
        review_now(run_id)
    monkeypatch.setattr(jobs.review, "open_checkpointer", open_checkpointer)
    # Setup check: only the input was saved, and the run is still running.
    saved = saved_snapshot(run_id, case_id)
    assert saved.metadata["step"] == -1
    assert saved.next == ()
    assert run_row(run_id).status == "running"

    claim = claim_now(run_id)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "completed"

    for task in tasks_of(run_id):
        assert task.execution == 1, task.agent
    assert len(tasks_of(run_id)) == 6
    assert memos_of(run_id) == [expected_memo]


# S6 on a resume: the deadline counts from the resume job's own start.
def test_a_resumes_deadline_counts_from_its_start(monkeypatch):
    run_id, claim = claimed_review(new_case())
    use_moving_clock(monkeypatch, 1250.0)
    seen = {}

    def recording_build(nodes, checkpointer):
        seen["nodes"] = nodes
        raise LookupError("stop here")

    monkeypatch.setattr(jobs.review, "build_review_graph", recording_build)
    resume_now(run_id, claim)
    assert seen["nodes"].deadline == 1300.0


# ---------- R10: the end with a lease ----------


def test_a_completed_run_leaves_no_checkpoint_no_lease_and_logs_no_secret(
    clock, case_a, caplog  # noqa: F811
):
    run_id = queued_review(case_a["case_id"])
    tokens = []

    class TokenReadingProvider(MockProvider):
        def complete(self, *arguments, **options):
            tokens.append(str(run_row(run_id).lease_token))
            return super().complete(*arguments, **options)

    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="ai.agent")

    assert review_now(run_id, TokenReadingProvider("normal")) == "completed"

    run = run_row(run_id)
    assert run.lease_until is None
    assert all_rows(run_id) == (0, 0, 0)
    # Setup check: the run had a lease while it worked.
    assert len(tokens) >= 1
    assert tokens[0] != "None"
    text_of_log = caplog.text
    for token in set(tokens):
        assert token not in text_of_log
    assert "postgresql://" not in text_of_log
    for line in seeded_page_lines(case_a["case_id"]):
        assert line not in text_of_log, line


# Every non-empty page line of at least 12 characters of the case's documents.
def seeded_page_lines(case_id) -> list[str]:
    lines = []
    with Session(engine) as session:
        statement = (
            select(PageRow.text)
            .join(DocumentRow, DocumentRow.id == PageRow.document_id)
            .where(DocumentRow.case_id == case_id)
        )
        for page_text in session.scalars(statement):
            for line in page_text.splitlines():
                line = line.strip()
                if len(line) >= 12:
                    lines.append(line)
    # Setup check: the case has page text.
    assert len(lines) >= 10
    return lines


def test_end_review_run_with_a_stale_token_leaves_the_run_and_its_checkpoints():
    run_id, token = leased_run(new_case(), seconds_left=10)
    write_saved_state(run_id, run_row(run_id).case_id, {"rounds": 0})
    rows = all_rows(run_id)
    assert rows[0] >= 1
    stale = Lease(run_id=run_id, token=uuid4(), seconds=LEASE_SECONDS)
    assert end_review_run(run_id, "completed", None, None, lease=stale) is False
    assert run_row(run_id).status == "running"
    assert all_rows(run_id) == rows


def test_end_review_run_without_a_lease_is_a_type_error():
    run_id, token = leased_run(new_case(), seconds_left=10)
    with pytest.raises(TypeError):
        end_review_run(run_id, "completed", None, None)
    assert run_row(run_id).status == "running"


# S4 end to end: at the cash flow analyst's second model call another job takes the
# run (a new token, as a claiming sweep writes). From that moment nothing of the old job
# is saved: no step, no task change, no checkpoint.
def test_a_job_whose_lease_was_taken_writes_nothing_more(clock, case_a, caplog):  # noqa: F811
    run_id = queued_review(case_a["case_id"])
    at_change = {}

    def take_the_run():
        change_token(run_id)
        at_change["token"] = run_row(run_id).lease_token
        at_change["steps"] = step_count(run_id)
        at_change["tasks"] = task_states(run_id)
        at_change["checkpoints"] = all_rows(run_id)

    provider = PromptCounter(action=("cash_flow_analyst", 2, take_the_run))
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id, provider) == "lease_lost"

    # Setup check: the token was changed during the run, after some work was saved.
    assert "token" in at_change
    assert at_change["steps"] >= 1
    assert at_change["checkpoints"][0] >= 1
    run = run_row(run_id)
    assert run.status == "running"
    assert run.lease_token == at_change["token"]
    assert step_count(run_id) == at_change["steps"]
    assert task_states(run_id) == at_change["tasks"]
    assert all_rows(run_id) == at_change["checkpoints"]
    lost = lines_starting(caplog, "review lease lost:")
    assert lost == [f"review lease lost: run_id={run_id} trace_id={run.trace_id}"]
    assert lines_starting(caplog, "agent run:") == []


# M1: a run deleted during the graph makes its next guarded write raise LeaseLost; the
# job finds the run gone first, so it answers "gone" with no "lease lost" line.
def test_a_run_deleted_while_the_graph_works_is_gone(clock, case_a, caplog):  # noqa: F811
    run_id = queued_review(case_a["case_id"])

    def delete_the_run():
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM agent_runs WHERE id = :id"), {"id": run_id})

    provider = PromptCounter(action=("cash_flow_analyst", 2, delete_the_run))
    caplog.set_level(logging.INFO, logger="ai.agent")

    assert review_now(run_id, provider) == "gone"

    assert run_row(run_id) is None
    assert lines_starting(caplog, "review lease lost:") == []
    assert messages_at_or_above(caplog, logging.ERROR) == []


# ---------- S4: every write of the job carries the job's lease ----------

GUARDED_WRITES = ["start_task", "skip_task", "end_task", "save_review_step", "end_review_run"]
SPIED_MODULES = [agents.review_loop, agents.review_graph, jobs.review]


class LeaseSpy:
    """Wraps every guarded write in every module that imports it, and count_resume in
    jobs.review. Each call records its lease and the token the run row held then."""

    def __init__(self, monkeypatch):
        self.calls = []
        for module in SPIED_MODULES:
            for name in GUARDED_WRITES:
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, self.wrap(name, getattr(module, name)))
        self.claims = []
        real_count_resume = jobs.review.count_resume

        def spying_count_resume(run_id, claim, lease_seconds):
            self.claims.append((run_id, claim))
            return real_count_resume(run_id, claim, lease_seconds)

        monkeypatch.setattr(jobs.review, "count_resume", spying_count_resume)

    def wrap(self, name: str, real):
        def spy(run_id, *arguments, **options):
            row_token = run_row(run_id).lease_token
            self.calls.append((name, run_id, options.get("lease", "missing"), row_token))
            return real(run_id, *arguments, **options)

        return spy

    def check(self, run_id) -> list[str]:
        names = []
        for name, call_run_id, lease, row_token in self.calls:
            if call_run_id != run_id:
                continue
            assert isinstance(lease, Lease), (name, lease)
            assert lease.run_id == run_id, name
            assert lease.token == row_token, name
            names.append(name)
        return names


def test_every_review_write_carries_the_jobs_lease(clock, case_a, monkeypatch):  # noqa: F811
    case_id = case_a["case_id"]
    spy = LeaseSpy(monkeypatch)
    seen = []

    # (1) A full first job.
    first = queued_review(case_id)
    assert review_now(first) == "completed"
    seen.extend(spy.check(first))

    # (2) A resume: the first job "dies" at the cash flow analyst's second call.
    resumed = queued_review(case_id)
    with pytest.raises(Killed):
        review_now(resumed, PromptCounter(kill_at=("cash_flow_analyst", 2)))
    claim = claim_now(resumed)
    assert resume_now(resumed, claim) == "completed"
    seen.extend(spy.check(resumed))
    assert spy.claims == [(resumed, claim)]

    # (3) A plan that leaves out two analysts, so skip_task runs.
    def only_cash_flow(given_case_id, session):
        analysis = analyse_case(given_case_id, session)
        ratios = []
        for ratio in analysis.ratios:
            if ratio.name in ["debt_service_coverage", "debt_service_coverage_with_new_loan"]:
                ratios.append(ratio)
            else:
                ratios.append(ratio.model_copy(update={"value": None, "needs_review": None}))
        return analysis.model_copy(update={"ratios": ratios})

    monkeypatch.setattr(agents.review_graph, "analyse_case", only_cash_flow)
    skipping = queued_review(case_id)
    assert review_now(skipping) == "completed"
    seen.extend(spy.check(skipping))

    for name in GUARDED_WRITES:
        assert name in seen, name
