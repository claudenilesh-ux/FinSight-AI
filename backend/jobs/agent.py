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
# Once a minute the sweep ends runs whose worker died. A run is never resumed.

import asyncio
import logging
import time
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from agents.loop import log_run_end, run_agent
from agents.store import ACTIVE_STATUSES, end_run, load_run
from ai.providers import get_embedder, get_provider
from database.connection import engine
from database.tables import AgentRunRow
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


# ---------- The sweep (R17 b) ----------


# Ends every queued or running run whose status has not changed for twice arq's lock:
# its worker died, or its job was lost. One UPDATE, so a run that changes meanwhile is
# not touched. Returns the ended runs as (id, case_id, trace_id).
def end_lost_runs(settings: JobSettings) -> list:
    lost_seconds = 2 * worker_lock_seconds(settings)
    cutoff = func.now() - timedelta(seconds=lost_seconds)
    statement = (
        update(AgentRunRow)
        .where(AgentRunRow.status.in_(ACTIVE_STATUSES), AgentRunRow.status_changed_at < cutoff)
        .values(
            status="stopped",
            stop_reason="interrupted",
            finished_at=func.now(),
            status_changed_at=func.now(),
        )
        .returning(AgentRunRow.id, AgentRunRow.case_id, AgentRunRow.trace_id)
    )
    with Session(engine) as session:
        ended = list(session.execute(statement))
        session.commit()
    return ended


async def sweep_agent_runs(ctx: dict) -> int:
    settings = job_settings(ctx)
    ended = await asyncio.to_thread(end_lost_runs, settings)
    for run_id, case_id, trace_id in ended:
        log_run_end(case_id, run_id, trace_id, "interrupted", None, time.monotonic())
    if len(ended) > 0:
        logger.info("Agent sweep: ended %d lost runs as interrupted.", len(ended))
    return len(ended)
