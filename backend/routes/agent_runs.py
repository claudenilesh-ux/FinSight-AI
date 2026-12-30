# The endpoints that start the memo agent and show the runs of both kinds
# (spec 07, R1 and R2; spec 08a, R2).
#
# Starting a run only inserts a "queued" row and puts a job on the queue: the agent
# itself runs in the worker (jobs/agent.py), because it can take minutes. The web app
# then reads the run every 2 seconds. A multi-agent review is started by
# routes/review_runs.py and read here, like a single run.
#
# Plain "def" routes: FastAPI runs them in a thread, and queuing uses asyncio.run there.

import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agents.loop import STOP_MESSAGES, log_run_end
from agents.review_agents import (
    AGENT_LABELS,
    AGENT_TASK_MESSAGES,
    REVIEW_AGENTS,
    REVIEW_MOST_STEPS,
    REVIEW_TOKEN_BUDGET,
)
from agents.safeguards import STEP_BUDGET_START
from agents.store import end_run
from audit import record_event
from database.connection import DbSession
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow, MemoRow
from jobs.queue import JobQueue
from routes.cases import get_case
from routes.common import reject_body
from validations.agent import (
    MOST_STEPS_SHOWN,
    TOKEN_BUDGET_SHOWN,
    AgentRun,
    AgentRunDetail,
    AgentStep,
    AgentTask,
)

router = APIRouter(prefix="/cases/{case_id}/agent-runs")

# How many runs the list shows (the newest).
MOST_RUNS_LISTED = 20
# The database index that allows one queued or running run per case (R12).
ONE_ACTIVE_RUN_INDEX = "uq_agent_runs_one_active"

RUN_IN_PROGRESS = "An agent run is already in progress for this case."
QUEUE_NOT_REACHABLE = "The job queue is not reachable. Try again later."
RUN_NOT_FOUND = "Agent run not found"

# The order of the agents in a run's detail: spec 07's single agent first, then the
# review's agents in the order of REVIEW_AGENTS (R2). Never by time or id.
AGENT_ORDER = ["memo_agent"] + REVIEW_AGENTS


# ---------- Building the answers ----------


# The memo of each run that has one: {run id: memo id}.
def memo_ids_of(session: DbSession, run_ids: list[UUID]) -> dict:
    memo_ids = {}
    if len(run_ids) == 0:
        return memo_ids
    query = select(MemoRow.run_id, MemoRow.id).where(MemoRow.run_id.in_(run_ids))
    for run_id, memo_id in session.execute(query):
        memo_ids[run_id] = memo_id
    return memo_ids


# The most steps and the token budget of a run of this kind (Shared contract):
# 16 and 60,000 for a single run, 32 and 69,000 for a review.
def most_steps_of(kind: str) -> int:
    if kind == "review":
        return REVIEW_MOST_STEPS
    return MOST_STEPS_SHOWN


def token_budget_of(kind: str) -> int:
    if kind == "review":
        return REVIEW_TOKEN_BUDGET
    return TOKEN_BUDGET_SHOWN


# The fields every run answer has, from the table row.
def run_fields(run: AgentRunRow, memo_id: UUID | None) -> dict:
    stop_message = None
    if run.stop_reason is not None:
        stop_message = STOP_MESSAGES[run.stop_reason]
    return {
        "id": run.id,
        "case_id": run.case_id,
        "kind": run.kind,
        "status": run.status,
        "stop_reason": run.stop_reason,
        "stop_message": stop_message,
        "stopped_agent": run.stopped_agent,
        "trace_id": run.trace_id,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "steps_used": run.steps_used,
        "step_budget": run.step_budget,
        "most_steps": most_steps_of(run.kind),
        "tokens_in": run.tokens_in,
        "tokens_out": run.tokens_out,
        "token_budget": token_budget_of(run.kind),
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "memo_id": memo_id,
        "resumes": run.resumes,
    }


def step_out(step: AgentStepRow) -> AgentStep:
    return AgentStep(
        agent=step.agent,
        agent_label=AGENT_LABELS[step.agent],
        execution=step.execution,
        step_number=step.step_number,
        tool=step.tool,
        arguments=step.arguments,
        outcome=step.outcome,
        progress=step.progress,
        summary=step.summary,
        tokens_in=step.tokens_in,
        tokens_out=step.tokens_out,
        attempts=step.attempts,
        latency_ms=step.latency_ms,
        created_at=step.created_at,
    )


def task_out(task: AgentTaskRow) -> AgentTask:
    stop_message = None
    if task.stop_reason is not None:
        stop_message = AGENT_TASK_MESSAGES[task.stop_reason]
    return AgentTask(
        agent=task.agent,
        label=AGENT_LABELS[task.agent],
        execution=task.execution,
        status=task.status,
        stop_reason=task.stop_reason,
        stop_message=stop_message,
        steps_used=task.steps_used,
        step_budget=task.step_budget,
        tokens_in=task.tokens_in,
        tokens_out=task.tokens_out,
        model=task.model,
        prompt_version=task.prompt_version,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


# The sort keys of the detail (R2): the agent's place in AGENT_ORDER, then its
# execution, then (for a step) the step number.
def task_order(task: AgentTaskRow) -> tuple:
    return (AGENT_ORDER.index(task.agent), task.execution)


def step_order(step: AgentStepRow) -> tuple:
    return (AGENT_ORDER.index(step.agent), step.execution, step.step_number)


# Every step of the run, in the order of step_order.
def steps_of(session: DbSession, run_id: UUID) -> list[AgentStep]:
    rows = list(session.scalars(select(AgentStepRow).where(AgentStepRow.run_id == run_id)))
    rows.sort(key=step_order)
    steps = []
    for row in rows:
        steps.append(step_out(row))
    return steps


# Every agent execution of the run, in the order of task_order. Empty for a single run.
def tasks_of(session: DbSession, run_id: UUID) -> list[AgentTask]:
    rows = list(session.scalars(select(AgentTaskRow).where(AgentTaskRow.run_id == run_id)))
    rows.sort(key=task_order)
    tasks = []
    for row in rows:
        tasks.append(task_out(row))
    return tasks


# The run of this case, or 404. A run of another case answers exactly like an unknown id.
def find_run(session: DbSession, case_id: UUID, run_id: UUID) -> AgentRunRow:
    query = select(AgentRunRow).where(AgentRunRow.id == run_id, AgentRunRow.case_id == case_id)
    run = session.scalar(query)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=RUN_NOT_FOUND)
    return run


# ---------- Starting a run (R1) ----------


# True when the error is the "one active run per case" index.
def is_one_active_run_error(error: IntegrityError) -> bool:
    diagnostics = getattr(error.orig, "diag", None)
    if diagnostics is None:
        return False
    return diagnostics.constraint_name == ONE_ACTIVE_RUN_INDEX


# The step budget a new run starts with: spec 07's 6 for a single run, the review's
# whole 32 for a review (each review agent has its own budget, agents/review_agents.py).
def first_step_budget(kind: str) -> int:
    if kind == "review":
        return REVIEW_MOST_STEPS
    return STEP_BUDGET_START


# Inserts the queued run of this kind ("single" or "review"), for both POST routes,
# with its audit event (spec 02b): action is "memo_run_started" or "review_run_started".
# Two requests at the same moment: the database lets only one in, whatever their kinds
# (one queued or running run per case), and the other gets 409 and writes no event.
def insert_run(session: DbSession, case_id: UUID, kind: str, action: str) -> AgentRunRow:
    run = AgentRunRow(
        id=uuid4(),
        case_id=case_id,
        kind=kind,
        status="queued",
        trace_id=uuid4().hex,
        step_budget=first_step_budget(kind),
    )
    session.add(run)
    try:
        record_event(session, case_id, action, subject_id=run.id)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if is_one_active_run_error(error):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=RUN_IN_PROGRESS) from None
        raise
    return run


@router.post(
    "",
    response_model=AgentRun,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(reject_body)],
)
def start_agent_run(case_id: UUID, session: DbSession, queue: JobQueue) -> AgentRun:
    # Step 1: the case. This stops with 404 "Case not found" if it does not exist.
    get_case(case_id, session)

    # Step 2: the queued run (409 when one is already queued or running).
    run = insert_run(session, case_id, "single", "memo_run_started")

    # Step 3: the job. Without the queue nothing would ever run it, so it ends at once.
    if not queue.enqueue_agent_run(run.id):
        end_run(run.id, "queue_unavailable")
        log_run_end(case_id, run.id, run.trace_id, "queue_unavailable", None, time.monotonic())
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=QUEUE_NOT_REACHABLE)

    # Not read again from the database: the case may be deleted by now (spec 19).
    return AgentRun(**run_fields(run, None))


# ---------- Reading runs (R2) ----------


@router.get("", response_model=list[AgentRun])
def list_agent_runs(case_id: UUID, session: DbSession) -> list[AgentRun]:
    get_case(case_id, session)
    query = (
        select(AgentRunRow)
        .where(AgentRunRow.case_id == case_id)
        .order_by(AgentRunRow.created_at.desc(), AgentRunRow.id)
        .limit(MOST_RUNS_LISTED)
    )
    runs = list(session.scalars(query))
    run_ids = []
    for run in runs:
        run_ids.append(run.id)
    memo_ids = memo_ids_of(session, run_ids)

    answers = []
    for run in runs:
        answers.append(AgentRun(**run_fields(run, memo_ids.get(run.id))))
    return answers


@router.get("/{run_id}", response_model=AgentRunDetail)
def get_agent_run(case_id: UUID, run_id: UUID, session: DbSession) -> AgentRunDetail:
    get_case(case_id, session)
    run = find_run(session, case_id, run_id)
    memo_ids = memo_ids_of(session, [run.id])
    return AgentRunDetail(
        **run_fields(run, memo_ids.get(run.id)),
        steps=steps_of(session, run.id),
        agents=tasks_of(session, run.id),
    )
