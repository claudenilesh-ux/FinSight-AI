# Reads and writes an agent run in the database (spec 07, R3, R14 and R15).
#
# Every function opens its own short session and closes it before it returns, so no
# database connection is held while the agent waits for the model (R3).

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, MemoRow

ACTIVE_STATUSES = ("queued", "running")


@dataclass
class RunInfo:
    """What the loop needs to know about a run when it starts."""

    id: UUID
    case_id: UUID
    status: str
    stop_reason: str | None
    trace_id: str
    step_budget: int


@dataclass
class StepRecord:
    """One step, as it is saved in agent_steps."""

    step_number: int
    tool: str | None
    arguments: dict | None
    outcome: str
    progress: bool
    summary: dict
    tokens_in: int
    tokens_out: int
    attempts: int
    latency_ms: int


@dataclass
class RunTotals:
    """The run's counts after a step, saved on the run so the screen shows them live."""

    steps_used: int
    step_budget: int
    tokens_in: int
    tokens_out: int
    model: str | None = None
    prompt_version: str | None = None


# The run, or None when it does not exist.
def load_run(run_id: UUID) -> RunInfo | None:
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        if run is None:
            return None
        return RunInfo(
            id=run.id,
            case_id=run.case_id,
            status=run.status,
            stop_reason=run.stop_reason,
            trace_id=run.trace_id,
            step_budget=run.step_budget,
        )


# Marks a queued run "running", with started_at now. Returns False when the run was
# not queued any more (for example a sweep ended it).
def mark_running(run_id: UUID) -> bool:
    with Session(engine) as session:
        statement = (
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.status == "queued")
            .values(status="running", started_at=func.now(), status_changed_at=func.now())
        )
        changed = session.execute(statement).rowcount
        session.commit()
        return changed == 1


# Saves one step and the run's counts after it, in one transaction.
def save_step(run_id: UUID, step: StepRecord, totals: RunTotals) -> None:
    with Session(engine) as session:
        session.add(
            AgentStepRow(
                run_id=run_id,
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
            )
        )
        run = session.get(AgentRunRow, run_id)
        if run is not None:
            run.steps_used = totals.steps_used
            run.step_budget = totals.step_budget
            run.tokens_in = totals.tokens_in
            run.tokens_out = totals.tokens_out
            # The model and prompt of the first successful model call.
            if run.model is None and totals.model is not None:
                run.model = totals.model
                run.prompt_version = totals.prompt_version
        session.commit()


# Ends the run with its one stop reason (R4). On "completed", the memo is created in the
# same transaction (R15), so a completed run always has its memo and a stopped run never
# has one. A run that has already ended (for example by the sweep) is left alone.
# Returns True when the run was ended here.
def end_run(run_id: UUID, reason: str, memo_sections: list | None = None) -> bool:
    status = "stopped"
    if reason == "completed":
        status = "completed"
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id, with_for_update=True)
        if run is None or run.status not in ACTIVE_STATUSES:
            session.rollback()
            return False
        run.status = status
        run.stop_reason = reason
        run.finished_at = func.now()
        run.status_changed_at = func.now()
        if status == "completed" and memo_sections is not None:
            session.add(
                MemoRow(
                    case_id=run.case_id,
                    run_id=run.id,
                    status="draft",
                    version=1,
                    sections=memo_sections,
                )
            )
        session.commit()
        return True
