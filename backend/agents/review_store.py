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
# The lease (spec 08b, R7): only the job that holds the run's current lease token may
# write anything of the run.
#   Lease                 the run id, the job's token and the lease length in seconds
#   renew_lease_in()      the first statement of every guarded transaction: renews the
#                         lease, or raises LeaseLost when another job owns the run
#   mark_review_running() the first job: queued -> running, with a new token
#   load_review_claim()   (status, claims, resumes, lease_token) of the run row
#   count_resume()        a resume job: counts the resume and ends the interrupted tasks
#   steps_spent()         the steps of all executions of one agent (budgets on resume)
#
# Every review write takes a REQUIRED keyword "lease". A call that forgets it is a
# TypeError, never a silent write without the guard. lease=None (written out) keeps
# spec 08a's behaviour: only 08a's direct unit tests and the route's
# "queue_unavailable" end use it.
#
# Lock order: a guarded transaction always locks the run row first (the renewal
# UPDATE), then task rows. So two guarded transactions, or one and the sweep, cannot
# deadlock. Every transaction runs at PostgreSQL's default READ COMMITTED (M19).
#
# Three analysts save at the same time, from three threads. So every count is
# INCREASED in SQL ("tokens_in = tokens_in + 5"), never written from a value the thread
# read before: two threads can never overwrite each other's numbers.
#
# Every function opens its own short session, so no connection is held while an agent
# waits for its model.

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from agents.review_agents import MOST_RESUMES, REVIEW_AGENTS
from agents.store import ACTIVE_STATUSES, RunTotals, StepRecord
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow, MemoRow

# The agent whose model and prompt version the run row shows (R18, M6): always the
# writer's, so they never depend on which analyst thread saved first.
RUN_MODEL_AGENT = "writer"


@dataclass(frozen=True)
class Lease:
    """The right of one job to write one review run (spec 08b)."""

    run_id: UUID
    token: UUID
    # How far each write moves lease_until ahead (REVIEW_LEASE_SECONDS).
    seconds: float


class LeaseLost(Exception):
    """Another job owns the run now (or the run ended or is gone): write nothing."""

    def __init__(self) -> None:
        # A fixed message: never a token or an id.
        super().__init__("The run's lease belongs to another job.")


# Renews the lease. This must be the FIRST statement of the session's transaction:
# the UPDATE locks the run row, so a sweep that claims the run at the same moment waits
# for this transaction (and then sees the renewed lease), or this UPDATE waits for the
# sweep (and then finds the new token and changes nothing).
# No row updated: the transaction is rolled back and LeaseLost raised.
def renew_lease_in(session: Session, lease: Lease) -> None:
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.id == lease.run_id,
            AgentRunRow.lease_token == lease.token,
            AgentRunRow.status == "running",
        )
        .values(lease_until=func.now() + timedelta(seconds=lease.seconds))
        .execution_options(synchronize_session=False)
    )
    changed = session.execute(statement).rowcount
    if changed != 1:
        session.rollback()
        raise LeaseLost()


# The guard of every review write: renew the lease when the job has one.
def renew_if_leased(session: Session, lease: Lease | None) -> None:
    if lease is not None:
        renew_lease_in(session, lease)


# The first job: a queued review becomes running with a new lease token, created by the
# database. Returns the token, or None when the run is not a queued review (anymore).
def mark_review_running(run_id: UUID, lease_seconds: float) -> UUID | None:
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.id == run_id,
            AgentRunRow.status == "queued",
            AgentRunRow.kind == "review",
        )
        .values(
            status="running",
            started_at=func.now(),
            status_changed_at=func.now(),
            lease_token=func.gen_random_uuid(),
            lease_until=func.now() + timedelta(seconds=lease_seconds),
        )
        .returning(AgentRunRow.lease_token)
        .execution_options(synchronize_session=False)
    )
    with Session(engine) as session:
        token = session.scalar(statement)
        session.commit()
        return token


# (status, claims, resumes, lease_token) of the run row, read in one plain SELECT, or
# None when the run is gone (Minor 3). The resume job uses it to check its claim number.
def load_review_claim(run_id: UUID) -> tuple[str, int, int, UUID | None] | None:
    statement = select(
        AgentRunRow.status, AgentRunRow.claims, AgentRunRow.resumes, AgentRunRow.lease_token
    ).where(AgentRunRow.id == run_id)
    with Session(engine) as session:
        row = session.execute(statement).first()
        if row is None:
            return None
        return (row.status, row.claims, row.resumes, row.lease_token)


# A resume job really starts (R9 (4)): in one transaction it counts the resume (only
# while the run's claim number is still "claim", the run is running and fewer than
# MOST_RESUMES resumes happened), renews the lease, and ends every task of the run that
# is still running as "interrupted".
# Returns the job's lease (its token read from the row, only after the claim matched)
# and the ended tasks as (agent, execution, steps_used, tokens_in, tokens_out), in
# REVIEW_AGENTS order, then by execution. (None, []) when no row was updated.
def count_resume(run_id: UUID, claim: int, lease_seconds: float) -> tuple[Lease | None, list]:
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.id == run_id,
            AgentRunRow.claims == claim,
            AgentRunRow.status == "running",
            AgentRunRow.resumes < MOST_RESUMES,
        )
        .values(
            resumes=AgentRunRow.resumes + 1,
            lease_until=func.now() + timedelta(seconds=lease_seconds),
        )
        .returning(AgentRunRow.lease_token)
        .execution_options(synchronize_session=False)
    )
    with Session(engine) as session:
        row = session.execute(statement).first()
        if row is None:
            session.rollback()
            return None, []
        ended_tasks = end_interrupted_tasks(session, run_id)
        session.commit()
    lease = Lease(run_id=run_id, token=row.lease_token, seconds=lease_seconds)
    return lease, ended_tasks


# Ends the run's running tasks as "interrupted" (their worker died) and returns them as
# (agent, execution, steps_used, tokens_in, tokens_out), sorted (M15).
def end_interrupted_tasks(session: Session, run_id: UUID) -> list:
    statement = (
        update(AgentTaskRow)
        .where(AgentTaskRow.run_id == run_id, AgentTaskRow.status == "running")
        .values(status="stopped", stop_reason="interrupted", finished_at=func.now())
        .returning(
            AgentTaskRow.agent,
            AgentTaskRow.execution,
            AgentTaskRow.steps_used,
            AgentTaskRow.tokens_in,
            AgentTaskRow.tokens_out,
        )
        .execution_options(synchronize_session=False)
    )
    ended_tasks = []
    for row in session.execute(statement):
        ended_tasks.append(
            (row.agent, row.execution, row.steps_used, row.tokens_in, row.tokens_out)
        )
    ended_tasks.sort(key=task_order)
    return ended_tasks


# The sort key of an ended task: its agent's place in REVIEW_AGENTS, then its execution.
def task_order(task: tuple) -> tuple[int, int]:
    agent = task[0]
    execution = task[1]
    return (REVIEW_AGENTS.index(agent), execution)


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
def start_task(run_id: UUID, agent: str, step_budget: int = 0, *, lease: Lease | None) -> int:
    with Session(engine) as session:
        renew_if_leased(session, lease)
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
def skip_task(run_id: UUID, agent: str, *, lease: Lease | None) -> int:
    with Session(engine) as session:
        renew_if_leased(session, lease)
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
def end_task(
    run_id: UUID, agent: str, execution: int, reason: str, *, lease: Lease | None
) -> bool:
    with Session(engine) as session:
        renew_if_leased(session, lease)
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
    *,
    lease: Lease | None,
) -> None:
    with Session(engine) as session:
        renew_if_leased(session, lease)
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


# True when an earlier step of the run (any execution of the risk analyst) was a refused
# submit_risks.
def risks_refused_before(run_id: UUID) -> bool:
    statement = select(func.count(AgentStepRow.id)).where(
        AgentStepRow.run_id == run_id,
        AgentStepRow.agent == "risk_analyst",
        AgentStepRow.tool == "submit_risks",
        AgentStepRow.outcome == "refused",
    )
    with Session(engine) as session:
        return session.scalar(statement) > 0


# The steps of every execution of the agent in this run (spec 08b: a resumed agent's
# step limit counts the steps of its interrupted executions too).
def steps_spent(run_id: UUID, agent: str) -> int:
    with Session(engine) as session:
        statement = select(func.coalesce(func.sum(AgentTaskRow.steps_used), 0)).where(
            AgentTaskRow.run_id == run_id, AgentTaskRow.agent == agent
        )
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
#   lease          the job's lease: the run must still hold its token (spec 08b);
#                  None only for a run that never had one (the route's queued run)
# In the same transaction the lease is cleared and the run's checkpoints are deleted,
# so "ended" and "no checkpoint" can never disagree (spec 08b, R10).
def end_review_run(
    run_id: UUID,
    reason: str,
    stopped_agent: str | None,
    memo_sections: list | None,
    *,
    lease: Lease | None,
) -> bool:
    # Imported here, not at the top: review_checkpoints imports this module (Lease,
    # LeaseLost), so a top-level import would make an import loop.
    from agents.review_checkpoints import delete_checkpoints

    status = "stopped"
    if reason == "completed":
        status = "completed"
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id, with_for_update=True)
        if run is None or run.status not in ACTIVE_STATUSES:
            session.rollback()
            return False
        if lease is not None and run.lease_token != lease.token:
            session.rollback()
            return False
        run.lease_until = None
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
        delete_checkpoints(session, run_id)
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
