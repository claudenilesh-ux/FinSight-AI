# The memo agent's background job and its sweep (spec 07, R13 and R17).
#
# The API inserts a "queued" run and puts the job "run_agent" on the queue
# (routes/agent_runs.py). The worker runs it here:
#
#   1. the run is not "queued" any more: a "running" run was lost by a worker that died
#      (arq ran the job again), so it is ended "interrupted"; any other run is left alone
#   2. otherwise the agent loop (agents/loop.py) runs in a thread, because it is plain
#      synchronous code and the Ollama client starts its own event loop
#
# Once a minute the sweep ends single runs whose worker died. A single run is never
# resumed. Multi-agent reviews belong to the review sweep in jobs/review.py, which
# resumes them (spec 08b): one owner per kind of run.

import asyncio
import logging
import time
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from agents.loop import log_run_end, run_agent, write_run_line
from agents.store import ACTIVE_STATUSES, RunTotals, end_run, load_run
from ai.providers import get_embedder, get_provider
from database.connection import engine
from database.tables import AgentRunRow, AgentTaskRow
from jobs.settings import JobSettings, read_job_settings
from jobs.time_limits import worker_lock_seconds

logger = logging.getLogger("jobs")


def job_settings(ctx: dict) -> JobSettings:
    if "settings" in ctx:
        return ctx["settings"]
    return read_job_settings()


# R17 (a): the job found its run not "queued". A "running" run is ended "interrupted";
# any other status is left alone. Returns what the job did.
def handle_run_not_queued(run) -> str:
    if run.status != "running":
        return "skipped"
    if end_run(run.id, "interrupted"):
        log_run_end(run.case_id, run.id, run.trace_id, "interrupted", None, time.monotonic())
    return "interrupted"


async def run_agent_job(ctx: dict, run_id: str) -> str:
    settings = job_settings(ctx)
    run = await asyncio.to_thread(load_run, UUID(run_id))
    if run is None:
        # The case was deleted, and its runs with it.
        return "gone"
    if run.status != "queued":
        return await asyncio.to_thread(handle_run_not_queued, run)

    # The loop runs in a thread: no database connection or event loop is shared with
    # the worker, and the loop's own limits (time, steps, tokens) end it.
    return await asyncio.to_thread(
        run_agent, run.id, get_provider(), get_embedder(), settings.agent_timeout_seconds
    )


# ---------- The sweep (R17 b; spec 08b R11) ----------


# Ends every queued or running SINGLE run whose status has not changed for twice arq's
# lock: its worker died, or its job was lost. One UPDATE, so a run that changes
# meanwhile is not touched. Review runs are left to the review sweep (spec 08b).
# In the same transaction, any "running" agent_tasks rows of those runs are ended
# "stopped" / "interrupted" (a single run has none; kept as a safe guard).
# Returns the ended runs as rows with their id, case, trace id, kind and counts.
def end_lost_runs(settings: JobSettings) -> list:
    lost_seconds = 2 * worker_lock_seconds(settings)
    cutoff = func.now() - timedelta(seconds=lost_seconds)
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.kind == "single",
            AgentRunRow.status.in_(ACTIVE_STATUSES),
            AgentRunRow.status_changed_at < cutoff,
        )
        .values(
            status="stopped",
            stop_reason="interrupted",
            finished_at=func.now(),
            status_changed_at=func.now(),
        )
        .returning(
            AgentRunRow.id,
            AgentRunRow.case_id,
            AgentRunRow.trace_id,
            AgentRunRow.kind,
            AgentRunRow.steps_used,
            AgentRunRow.step_budget,
            AgentRunRow.tokens_in,
            AgentRunRow.tokens_out,
            AgentRunRow.model,
            AgentRunRow.prompt_version,
        )
    )
    with Session(engine) as session:
        ended = list(session.execute(statement))
        run_ids = []
        for run in ended:
            run_ids.append(run.id)
        end_running_tasks_of(session, run_ids)
        session.commit()
    return ended


# The review agents still "running" in these runs: their worker died with the run.
def end_running_tasks_of(session: Session, run_ids: list) -> None:
    if len(run_ids) == 0:
        return
    statement = (
        update(AgentTaskRow)
        .where(AgentTaskRow.run_id.in_(run_ids), AgentTaskRow.status == "running")
        .values(status="stopped", stop_reason="interrupted", finished_at=func.now())
    )
    session.execute(statement)


# The "agent run:" line of a run the sweep ended, with its kind and the counts of its
# row. The sweep never saw the run work, so its time is 0 seconds.
def log_swept_run(run) -> None:
    totals = RunTotals(
        steps_used=run.steps_used,
        step_budget=run.step_budget,
        tokens_in=run.tokens_in,
        tokens_out=run.tokens_out,
        model=run.model,
        prompt_version=run.prompt_version,
    )
    write_run_line(
        run.case_id, run.id, run.trace_id, "interrupted", totals, 0.0, kind=run.kind
    )


async def sweep_agent_runs(ctx: dict) -> int:
    settings = job_settings(ctx)
    ended = await asyncio.to_thread(end_lost_runs, settings)
    for run in ended:
        log_swept_run(run)
    if len(ended) > 0:
        logger.info("Agent sweep: ended %d lost runs as interrupted.", len(ended))
    return len(ended)
