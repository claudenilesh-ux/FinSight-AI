# Reads and writes the trace of a multi-agent review (spec 08a, R13 and R18).
#
#   start_task()        a new agent_tasks row "running" for one execution of an agent
#   skip_task()         one "skipped" row for an analyst that is not in the plan
#   end_task()          ends an execution with its status and stop reason
#   save_review_step()  one agent_steps row, and the counts of the run and the task
#   tokens_spent()      the tokens of all executions of one agent (the writer's budget)
#   end_review_run()    ends the run (with the memo on "completed") and its running tasks
#   review_totals()     the run's counts, for the "agent run:" log line
#
# Three analysts save at the same time, from three threads. So every count is
# INCREASED in SQL ("tokens_in = tokens_in + 5"), never written from a value the thread
# read before: two threads can never overwrite each other's numbers.
#
# Every function opens its own short session, so no connection is held while an agent
# waits for its model.

from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from agents.store import ACTIVE_STATUSES, RunTotals, StepRecord
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow, MemoRow

# The agent whose model and prompt version the run row shows (R18, M6): always the
# writer's, so they never depend on which analyst thread saved first.
RUN_MODEL_AGENT = "writer"


# The status that goes with an agent's stop reason (Shared contract).
def task_status_for(reason: str) -> str:
    if reason == "completed":
        return "completed"
    if reason == "skipped":
        return "skipped"
    return "stopped"


# The next execution number of the agent in this run: 1, then 2, 3, ...
def next_execution(session: Session, run_id: UUID, agent: str) -> int:
    statement = select(func.max(AgentTaskRow.execution)).where(
        AgentTaskRow.run_id == run_id, AgentTaskRow.agent == agent
    )
    highest = session.scalar(statement)
    if highest is None:
        return 1
    return highest + 1


# Inserts a "running" row for a new execution of the agent and returns its number.
def start_task(run_id: UUID, agent: str, step_budget: int = 0) -> int:
    with Session(engine) as session:
        execution = next_execution(session, run_id, agent)
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
                status="running",
                step_budget=step_budget,
            )
        )
        session.commit()
        return execution


# An analyst that is not in the plan: one "skipped" row with 0 steps (R4).
def skip_task(run_id: UUID, agent: str) -> int:
    with Session(engine) as session:
        execution = next_execution(session, run_id, agent)
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
                status="skipped",
                stop_reason="skipped",
                finished_at=func.now(),
            )
        )
        session.commit()
        return execution


# Ends one execution. A row that has already ended (for example by the sweep) is left
# alone. Returns True when the row was ended here.
def end_task(run_id: UUID, agent: str, execution: int, reason: str) -> bool:
    with Session(engine) as session:
        statement = (
            update(AgentTaskRow)
            .where(
                AgentTaskRow.run_id == run_id,
                AgentTaskRow.agent == agent,
                AgentTaskRow.execution == execution,
                AgentTaskRow.status == "running",
            )
            .values(status=task_status_for(reason), stop_reason=reason, finished_at=func.now())
        )
        changed = session.execute(statement).rowcount
        session.commit()
        return changed == 1


# Saves one step of one agent execution. In the same transaction the run's and the
# task's counts grow by this step's numbers, and the task's step budget is set.
#   model, prompt_version  of this step's successful model call, or None
def save_review_step(
    run_id: UUID,
    agent: str,
    execution: int,
    step: StepRecord,
    step_budget: int,
    model: str | None = None,
    prompt_version: str | None = None,
) -> None:
    with Session(engine) as session:
        session.add(
            AgentStepRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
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
        add_to_task(session, run_id, agent, execution, step, step_budget, model, prompt_version)
        add_to_run(session, run_id, agent, step, model, prompt_version)
        session.commit()


def add_to_task(session, run_id, agent, execution, step, step_budget, model, prompt_version):
    values = {
        "steps_used": AgentTaskRow.steps_used + 1,
        "step_budget": step_budget,
        "tokens_in": AgentTaskRow.tokens_in + step.tokens_in,
        "tokens_out": AgentTaskRow.tokens_out + step.tokens_out,
    }
    # The first successful model call of the execution keeps its model and prompt.
    if model is not None:
        values["model"] = func.coalesce(AgentTaskRow.model, model)
        values["prompt_version"] = func.coalesce(AgentTaskRow.prompt_version, prompt_version)
    statement = (
        update(AgentTaskRow)
        .where(
            AgentTaskRow.run_id == run_id,
            AgentTaskRow.agent == agent,
            AgentTaskRow.execution == execution,
        )
        .values(**values)
    )
    session.execute(statement)


def add_to_run(session, run_id, agent, step, model, prompt_version):
    values = {
        "steps_used": AgentRunRow.steps_used + 1,
        "tokens_in": AgentRunRow.tokens_in + step.tokens_in,
        "tokens_out": AgentRunRow.tokens_out + step.tokens_out,
    }
    # Only the writer's first successful call names the run's model and prompt (M6).
    if agent == RUN_MODEL_AGENT and model is not None:
        values["model"] = func.coalesce(AgentRunRow.model, model)
        values["prompt_version"] = func.coalesce(AgentRunRow.prompt_version, prompt_version)
    statement = update(AgentRunRow).where(AgentRunRow.id == run_id).values(**values)
    session.execute(statement)


# Tokens in plus tokens out of every execution of the agent in this run (R7: the
# writer's earlier drafts count against its budget).
def tokens_spent(run_id: UUID, agent: str) -> int:
    with Session(engine) as session:
        statement = select(
            func.coalesce(func.sum(AgentTaskRow.tokens_in + AgentTaskRow.tokens_out), 0)
        ).where(AgentTaskRow.run_id == run_id, AgentTaskRow.agent == agent)
        return int(session.scalar(statement))


# The reason a still-running task gets when the run ends (Shared contract).
def task_reason_at_run_end(run_reason: str) -> str:
    if run_reason == "error":
        return "error"
    return "interrupted"


# Ends the review run with its one stop reason (spec 07's end_run rules). On
# "completed" the memo is created in the same transaction. Every task of the run still
# "running" is ended in that transaction too. A run that has already ended is left
# alone. Returns True when the run was ended here.
#   stopped_agent  the agent that stopped the run, only for "agent_stopped"
def end_review_run(
    run_id: UUID, reason: str, stopped_agent: str | None, memo_sections: list | None
) -> bool:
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
        run.stopped_agent = stopped_agent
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
        end_running_tasks(session, run_id, task_reason_at_run_end(reason))
        session.commit()
        return True


def end_running_tasks(session: Session, run_id: UUID, reason: str) -> None:
    statement = (
        update(AgentTaskRow)
        .where(AgentTaskRow.run_id == run_id, AgentTaskRow.status == "running")
        .values(status="stopped", stop_reason=reason, finished_at=func.now())
    )
    session.execute(statement)


# The run's counts as the run row has them (the "agent run:" line, R30).
def review_totals(run_id: UUID) -> RunTotals:
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        if run is None:
            return RunTotals(steps_used=0, step_budget=0, tokens_in=0, tokens_out=0)
        return RunTotals(
            steps_used=run.steps_used,
            step_budget=run.step_budget,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            model=run.model,
            prompt_version=run.prompt_version,
        )
