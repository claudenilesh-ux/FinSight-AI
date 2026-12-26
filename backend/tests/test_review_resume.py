"""Resume without repeating finished agents (spec 08b, R13).

(a) a real worker process, killed with SIGKILL while the cash flow analyst works, then
the review sweep's claim and the resume job in this process; (b) killed after the graph
ended; (c) killed during the writer; (d) tokens and steps of an interrupted execution
count on resume; (e) killed a third time. Every test first asserts that its setup
worked (mistakes.md); the SIGKILL test never skips."""

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

import agents.review_loop
import jobs.review
from database.connection import engine
from database.tables import AgentStepRow, AgentTaskRow
from jobs.queue import FakeQueue
from jobs.review import claim_lost_reviews, end_spent_reviews
from main import app
from test_agent_job import job_settings, set_run
from test_agent_loop import case_a  # noqa: F401 (fixture)
from test_review_checkpoints import all_rows
from test_review_graph import memos_of
from test_review_isolation import Killed
from test_review_job import (
    PromptCounter,
    add_task,
    claim_now,
    claimed_review,
    normal_memo,
    queued_review,
    resume_now,
    review_now,
    run_row,
)
from test_review_lease import leased_run, new_case
from test_review_sweep import insert_checkpoint_rows
from test_review_loop import clock  # noqa: F401 (fixture)

BACKEND = Path(__file__).parents[1]
CHILD = "tests/review_kill_child.py"
# The parent waits at most this long for the moment to kill the child (M6).
SETUP_SECONDS = 10
POLL_SECONDS = 0.1
FINISHED_ANALYSTS = ["balance_sheet_analyst", "profit_and_loss_analyst"]

client = TestClient(app)


# Every task row of the run with its counts, sorted, to compare before and after.
def task_rows(run_id) -> list[tuple]:
    rows = []
    with Session(engine) as session:
        for task in session.scalars(select(AgentTaskRow).where(AgentTaskRow.run_id == run_id)):
            rows.append(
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
    rows.sort()
    return rows


def rows_of_agent(run_id, agent: str) -> list[tuple]:
    found = []
    for row in task_rows(run_id):
        if row[0] == agent:
            found.append(row)
    return found


# The steps of one agent as (execution, step number, tool, arguments), sorted.
def steps_of_agent(run_id, agent: str) -> list[tuple]:
    steps = []
    with Session(engine) as session:
        statement = select(AgentStepRow).where(
            AgentStepRow.run_id == run_id, AgentStepRow.agent == agent
        )
        for step in session.scalars(statement):
            steps.append((step.execution, step.step_number, step.tool, step.arguments))
    steps.sort(key=step_sort_key)
    return steps


def step_sort_key(step: tuple) -> tuple:
    return (step[0], step[1])


def checkpoint_write_rows(run_id) -> int:
    with Session(engine) as session:
        statement = text("SELECT count(*) FROM checkpoint_writes WHERE thread_id = :t")
        return session.scalar(statement, {"t": str(run_id)})


# What the parent waits for before the kill (R13 (a)): the two analysts completed, the
# cash flow analyst's execution 1 running with at least one step, and at least one
# checkpoint_writes row. Returns the problems still open (empty: the moment has come).
def kill_moment_problems(run_id) -> list[str]:
    problems = []
    for agent in FINISHED_ANALYSTS:
        rows = rows_of_agent(run_id, agent)
        if len(rows) != 1 or rows[0][2] != "completed":
            problems.append(f"{agent}: {rows}")
    cash_flow = rows_of_agent(run_id, "cash_flow_analyst")
    if len(cash_flow) != 1 or cash_flow[0][2] != "running" or cash_flow[0][4] < 1:
        problems.append(f"cash_flow_analyst: {cash_flow}")
    if checkpoint_write_rows(run_id) < 1:
        problems.append("no checkpoint_writes row yet")
    return problems


def child_environment() -> dict:
    environment = dict(os.environ)
    environment["LLM_MOCK_MODE"] = "slow_cash_flow"
    return environment


def read_output(output_path: str) -> str:
    return Path(output_path).read_text(errors="replace")[-3000:]


# Waits until the moment to kill has come. Fails (never skips) with what it saw.
def wait_for_kill_moment(child, run_id, output_path: str) -> None:
    deadline = time.monotonic() + SETUP_SECONDS
    problems = kill_moment_problems(run_id)
    while len(problems) > 0:
        if child.poll() is not None:
            message = f"the child stopped (code {child.returncode}): {read_output(output_path)}"
            raise AssertionError(message)
        if time.monotonic() > deadline:
            message = (
                f"after {SETUP_SECONDS} s the kill moment did not come: {problems}; "
                f"child output: {read_output(output_path)}"
            )
            raise AssertionError(message)
        time.sleep(POLL_SECONDS)
        problems = kill_moment_problems(run_id)


# R13 (a): a real process, a real SIGKILL.
def test_a_killed_worker_is_resumed_without_repeating_finished_analysts(clock, case_a):  # noqa: F811
    case_id = case_a["case_id"]
    expected_memo = normal_memo(case_id)

    response = client.post(f"/cases/{case_id}/review-runs")
    assert response.status_code == 202, response.text
    run_id = UUID(response.json()["id"])
    assert run_row(run_id).status == "queued"

    with tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False) as output:
        output_path = output.name
        child = subprocess.Popen(
            [sys.executable, CHILD, str(run_id)],
            cwd=BACKEND,
            env=child_environment(),
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            wait_for_kill_moment(child, run_id, output_path)
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
    assert child.returncode == -9, read_output(output_path)
    os.unlink(output_path)

    # What the killed worker left.
    at_kill = {}
    for agent in FINISHED_ANALYSTS:
        at_kill[agent] = (rows_of_agent(run_id, agent), steps_of_agent(run_id, agent))
    interrupted_steps = rows_of_agent(run_id, "cash_flow_analyst")[0][4]
    assert interrupted_steps >= 1
    assert run_row(run_id).status == "running"

    # The sweep claims the run; the resume job runs here.
    claim = claim_now(run_id)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "completed"

    assert provider.calls.get("balance_sheet_analyst", 0) == 0
    assert provider.calls.get("profit_and_loss_analyst", 0) == 0
    assert provider.calls["cash_flow_analyst"] == 3
    assert provider.calls["risk_analyst"] == 4
    assert provider.calls["memo_writer"] == 1
    for agent in FINISHED_ANALYSTS:
        rows, steps = at_kill[agent]
        assert len(rows) == 1
        assert rows[0][4] == 3
        assert (rows_of_agent(run_id, agent), steps_of_agent(run_id, agent)) == (rows, steps)
    cash_flow = rows_of_agent(run_id, "cash_flow_analyst")
    assert len(cash_flow) == 2
    assert cash_flow[0][1:5] == (1, "stopped", "interrupted", interrupted_steps)
    assert cash_flow[1][1:5] == (2, "completed", "completed", 3)
    run = run_row(run_id)
    assert run.resumes == 1
    assert run.steps_used == 15 + interrupted_steps
    assert memos_of(run_id) == [expected_memo]
    assert all_rows(run_id) == (0, 0, 0)


# R13 (b): killed after the graph ended, before the run row was ended.
def test_a_run_killed_after_its_graph_ended_is_ended_from_the_saved_state(
    clock, case_a, monkeypatch  # noqa: F811
):
    case_id = case_a["case_id"]
    expected_memo = normal_memo(case_id)
    run_id = queued_review(case_id)
    real_end_after_graph = jobs.review.end_after_graph

    def killed_before_the_end(job, state):
        raise Killed()

    monkeypatch.setattr(jobs.review, "end_after_graph", killed_before_the_end)
    try:
        review_now(run_id)
        raise AssertionError("the job was not killed")
    except Killed:
        pass
    monkeypatch.setattr(jobs.review, "end_after_graph", real_end_after_graph)
    # Setup check: the run is still running, its graph's end is saved.
    assert run_row(run_id).status == "running"
    assert all_rows(run_id)[0] >= 1
    tasks_before = task_rows(run_id)

    claim = claim_now(run_id)
    provider = PromptCounter()
    assert resume_now(run_id, claim, provider) == "completed"

    assert provider.total() == 0
    assert task_rows(run_id) == tasks_before
    assert memos_of(run_id) == [expected_memo]
    assert all_rows(run_id) == (0, 0, 0)


# R13 (c): killed during the writer; its new execution keeps round 1 (M3).
def test_a_run_killed_during_the_writer_keeps_its_round(clock, case_a):  # noqa: F811
    case_id = case_a["case_id"]
    expected_memo = normal_memo(case_id)
    run_id = queued_review(case_id)
    try:
        review_now(run_id, PromptCounter(kill_at=("memo_writer", 1)))
        raise AssertionError("the job was not killed")
    except Killed:
        pass
    # Setup check: the writer's execution 1 is running.
    assert rows_of_agent(run_id, "writer")[0][1:3] == (1, "running")

    claim = claim_now(run_id)
    assert resume_now(run_id, claim) == "completed"

    writer = rows_of_agent(run_id, "writer")
    assert len(writer) == 2
    assert writer[0][1:4] == (1, "stopped", "interrupted")
    assert writer[1][1:4] == (2, "completed", "completed")
    [step] = steps_of_agent(run_id, "writer")
    assert step[0] == 2
    assert step[3]["round"] == 1
    assert len(rows_of_agent(run_id, "critic")) == 1
    assert memos_of(run_id) == [expected_memo]


# Records what the cash flow analyst's executions get: the token budget of each
# generate call and the limits of each execution.
def spy_on_cash_flow(monkeypatch) -> dict:
    seen = {"token_budgets": [], "most_steps": []}
    real_generate = agents.review_loop.generate
    real_limits_for = agents.review_loop.limits_for

    def spying_generate(prompt_name, *arguments, **options):
        if prompt_name == "cash_flow_analyst":
            seen["token_budgets"].append(options.get("token_budget"))
        return real_generate(prompt_name, *arguments, **options)

    def spying_limits_for(limits, deadline, token_budget, most_steps=None):
        result = real_limits_for(limits, deadline, token_budget, most_steps)
        if limits is agents.review_loop.AGENT_LIMITS["cash_flow_analyst"]:
            seen["most_steps"].append(result.most_steps)
        return result

    monkeypatch.setattr(agents.review_loop, "generate", spying_generate)
    monkeypatch.setattr(agents.review_loop, "limits_for", spying_limits_for)
    return seen


# R13 (d): the interrupted execution's tokens and steps count on resume (S5, M2).
def test_a_resumed_agent_gets_what_its_interrupted_execution_left(
    clock, case_a, monkeypatch  # noqa: F811
):
    run_id = queued_review(case_a["case_id"])
    try:
        review_now(run_id, PromptCounter(kill_at=("cash_flow_analyst", 2)))
        raise AssertionError("the job was not killed")
    except Killed:
        pass
    [interrupted] = rows_of_agent(run_id, "cash_flow_analyst")
    # Setup check: one step with its tokens was saved before the kill.
    assert interrupted[4] == 1
    spent = interrupted[5] + interrupted[6]
    assert spent > 0
    budget = agents.review_loop.AGENT_LIMITS["cash_flow_analyst"].token_budget
    most_steps = agents.review_loop.AGENT_LIMITS["cash_flow_analyst"].most_steps
    assert (budget, most_steps) == (12000, 6)

    seen = spy_on_cash_flow(monkeypatch)
    claim = claim_now(run_id)
    assert resume_now(run_id, claim) == "completed"

    assert seen["token_budgets"][0] == 12000 - spent
    assert seen["most_steps"] == [5]


def resume_with_a_seeded_interruption(monkeypatch, case_id, steps: int, tokens_in: int):
    run_id, claim = claimed_review(case_id)
    add_task(run_id, "cash_flow_analyst", 1, "running", steps=steps)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_tasks SET tokens_in = :t, tokens_out = 0 "
                "WHERE run_id = :id AND agent = 'cash_flow_analyst'"
            ),
            {"t": tokens_in, "id": run_id},
        )
    provider = PromptCounter()
    resume_now(run_id, claim, provider)
    return run_id, provider


def test_a_resumed_agent_with_no_step_left_stops_at_once(clock, case_a, monkeypatch):  # noqa: F811
    run_id, provider = resume_with_a_seeded_interruption(monkeypatch, case_a["case_id"], 6, 10)
    cash_flow = rows_of_agent(run_id, "cash_flow_analyst")
    assert cash_flow[0][1:5] == (1, "stopped", "interrupted", 6)
    assert cash_flow[1][1:5] == (2, "stopped", "step_budget", 0)
    assert provider.calls.get("cash_flow_analyst", 0) == 0


# M5: steps left, but the whole token budget used.
def test_a_resumed_agent_with_no_token_left_stops_at_once(
    clock, case_a, monkeypatch, caplog  # noqa: F811
):
    caplog.set_level("INFO", logger="ai.agent")
    run_id, provider = resume_with_a_seeded_interruption(
        monkeypatch, case_a["case_id"], 1, 12000
    )
    cash_flow = rows_of_agent(run_id, "cash_flow_analyst")
    assert cash_flow[1][1:5] == (2, "stopped", "token_budget", 0)
    assert provider.calls.get("cash_flow_analyst", 0) == 0
    lines = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("review agent:") and "agent=cash_flow_analyst execution=2 " in message:
            lines.append(message)
    assert len(lines) == 1
    assert "stop_reason=token_budget steps=0" in lines[0]


# R13 (e): killed a third time: the sweep ends the run.
def test_a_run_killed_a_third_time_is_ended_interrupted():
    run_id, token = leased_run(new_case(), seconds_left=-1)
    set_run(run_id, resumes=2)
    insert_checkpoint_rows(run_id)
    # Setup check: the run has checkpoints, and the review sweep would not claim it.
    assert all_rows(run_id) == (1, 1, 1)
    queue = FakeQueue()
    assert claim_lost_reviews(job_settings(), queue) == []

    assert len(end_spent_reviews(job_settings())) == 1

    run = run_row(run_id)
    assert (run.status, run.stop_reason, run.resumes) == ("stopped", "interrupted", 2)
    assert all_rows(run_id) == (0, 0, 0)
