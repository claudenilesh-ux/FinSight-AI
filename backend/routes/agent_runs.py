# The endpoints that start the memo agent and show its runs (spec 07, R1 and R2).
#
# Starting a run only inserts a "queued" row and puts a job on the queue: the agent
# itself runs in the worker (jobs/agent.py), because it can take minutes. The web app
# then reads the run every 2 seconds.
#
# Plain "def" routes: FastAPI runs them in a thread, and queuing uses asyncio.run there.

import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agents.loop import STOP_MESSAGES, log_run_end
from agents.safeguards import STEP_BUDGET_START
from agents.store import end_run
from database.connection import DbSession
from database.tables import AgentRunRow, MemoRow
from jobs.queue import JobQueue
from routes.cases import get_case
from routes.common import reject_body
from validations.agent import AgentRun, AgentRunDetail, AgentStep

router = APIRouter(prefix="/cases/{case_id}/agent-runs")

# How many runs the list shows (the newest).
MOST_RUNS_LISTED = 20
# The database index that allows one queued or running run per case (R12).
ONE_ACTIVE_RUN_INDEX = "uq_agent_runs_one_active"

RUN_IN_PROGRESS = "An agent run is already in progress for this case."
QUEUE_NOT_REACHABLE = "The job queue is not reachable. Try again later."
RUN_NOT_FOUND = "Agent run not found"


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


# The fields every run answer has, from the table row.
def run_fields(run: AgentRunRow, memo_id: UUID | None) -> dict:
    stop_message = None
    if run.stop_reason is not None:
        stop_message = STOP_MESSAGES[run.stop_reason]
    return {
        "id": run.id,
        "case_id": run.case_id,
        "status": run.status,
        "stop_reason": run.stop_reason,
        "stop_message": stop_message,
        "trace_id": run.trace_id,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "steps_used": run.steps_used,
        "step_budget": run.step_budget,
        "tokens_in": run.tokens_in,
        "tokens_out": run.tokens_out,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "memo_id": memo_id,
    }


def step_out(step) -> AgentStep:
    return AgentStep(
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


# Inserts the queued run. Two requests at the same moment: the database lets only one in.
def insert_queued_run(session: DbSession, case_id: UUID) -> AgentRunRow:
    run = AgentRunRow(
        case_id=case_id,
        status="queued",
        trace_id=uuid4().hex,
        step_budget=STEP_BUDGET_START,
    )
    session.add(run)
    try:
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
    run = insert_queued_run(session, case_id)

    # Step 3: the job. Without the queue nothing would ever run it, so it ends at once.
    if not queue.enqueue_agent_run(run.id):
        end_run(run.id, "queue_unavailable")
        log_run_end(case_id, run.id, run.trace_id, "queue_unavailable", None, time.monotonic())
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=QUEUE_NOT_REACHABLE)

    session.refresh(run)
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
    steps = []
    for step in run.steps:
        steps.append(step_out(step))
    return AgentRunDetail(**run_fields(run, memo_ids.get(run.id)), steps=steps)
