# The multi-agent review's background job (spec 08a, R13).
#
# The API inserts a "queued" review run and puts the job "run_review" on the queue
# (routes/review_runs.py). The worker runs it here, in a thread:
#
#   1. load the run; a run that is gone (its case was deleted) → "gone"
#   2. the run is not "queued": a "running" run was lost by a worker that died, so it is
#      ended "interrupted"; any other run is left alone ("skipped")
#   3. mark it "running", with started_at
#   4. build the graph's nodes from the run row and run the graph (agents/review_graph.py)
#   5. end the run with the graph's stop reason; on "completed" the memo is created in
#      the same transaction (agents/review_store.py)
#   6. any error ends the run "error", with one log line that names only the error's type
#
# A review is never resumed (that is spec 08b): arq never runs the job twice, and the
# sweep in jobs/agent.py ends a review whose worker died.

import asyncio
import logging
import time
from uuid import UUID

from agents import review_loop
from agents.loop import write_run_line
from agents.review_agents import GRAPH_STEP_LIMIT
from agents.review_graph import ReviewNodes, build_review_graph, invoke_graph, memo_sections_of
from agents.review_store import end_review_run, review_totals
from agents.store import RunInfo, load_run, mark_running
from ai.providers import Embedder, Provider, get_embedder, get_provider
from jobs.agent import job_settings

logger = logging.getLogger("ai.agent")

# The graph's config (R3): at most 25 supersteps, and the three analysts at once.
GRAPH_CONFIG = {"recursion_limit": GRAPH_STEP_LIMIT, "max_concurrency": 3}


# Writes the run's one "agent run:" line, with the totals read from the run row.
def log_review_end(run: RunInfo, reason: str, stopped_agent, started_real: float) -> None:
    seconds = time.monotonic() - started_real
    totals = review_totals(run.id)
    write_run_line(
        run.case_id,
        run.id,
        run.trace_id,
        reason,
        totals,
        seconds,
        kind="review",
        stopped_agent=stopped_agent,
    )


# Step 2: the job found its run not "queued". A "running" run is ended "interrupted";
# any other status is left alone. Returns what the job did.
def handle_review_not_queued(run: RunInfo, started_real: float) -> str:
    if run.status != "running":
        return "skipped"
    if end_review_run(run.id, "interrupted", None, None):
        log_review_end(run, "interrupted", None, started_real)
    return "interrupted"


# Step 4: runs the graph to its end and returns the final state.
#   timeout_seconds  the whole review's time (AGENT_TIMEOUT_SECONDS)
def run_graph(run: RunInfo, provider: Provider, embedder: Embedder, timeout_seconds: float):
    deadline = review_loop.now() + timeout_seconds
    nodes = ReviewNodes(provider, embedder, run.id, run.case_id, deadline, run.trace_id)
    graph = build_review_graph(nodes)
    return invoke_graph(graph, {}, GRAPH_CONFIG)


# Step 5: ends the run with the graph's stop reason. Returns the reason, or "gone" when
# the run was deleted meanwhile.
def end_after_graph(run: RunInfo, state: dict, started_real: float) -> str:
    reason = state.get("stop_reason")
    if reason is None:
        # Every path to END sets a reason; a graph that did not is a bug.
        raise ValueError("The graph ended without a stop reason.")
    stopped_agent = state.get("stopped_agent")
    memo_sections = None
    if reason == "completed":
        memo_sections = memo_sections_of(state)

    if end_review_run(run.id, reason, stopped_agent, memo_sections):
        log_review_end(run, reason, stopped_agent, started_real)
        return reason
    # Not ended here: the run was deleted, or the sweep ended it first.
    current = load_run(run.id)
    if current is None:
        return "gone"
    return current.stop_reason


# Step 6: ends the run "error" if it still exists. If even that fails (the database is
# down), the sweep ends it later as "interrupted".
def end_after_error(run: RunInfo, started_real: float) -> str:
    try:
        ended = end_review_run(run.id, "error", None, None)
        if ended:
            log_review_end(run, "error", None, started_real)
            return "error"
        if load_run(run.id) is None:
            return "gone"
    except Exception as error:
        logger.error(
            "review run could not be ended: run_id=%s trace_id=%s error=%s",
            run.id,
            run.trace_id,
            type(error).__name__,
        )
    return "error"


# The whole job for one review run. A plain function, so the tests can call it.
# Returns the stop reason, or "gone", "skipped" or "interrupted" (steps 1 to 3).
def run_review(run_id: UUID, provider: Provider, embedder: Embedder, timeout_seconds: float) -> str:
    started_real = time.monotonic()

    # Step 1: the run.
    run = load_run(run_id)
    if run is None:
        return "gone"

    # Step 2: only a queued run is started.
    if run.status != "queued":
        return handle_review_not_queued(run, started_real)

    # Step 3: "running", unless something else changed it meanwhile.
    if not mark_running(run_id):
        return "skipped"

    # Steps 4 and 5, with step 6 for any error (also LangGraph's GraphRecursionError).
    try:
        state = run_graph(run, provider, embedder, timeout_seconds)
        return end_after_graph(run, state, started_real)
    except Exception as error:
        # Only the type of the error: its message could hold document text.
        logger.error(
            "review run failed: run_id=%s trace_id=%s error=%s",
            run.id,
            run.trace_id,
            type(error).__name__,
        )
        return end_after_error(run, started_real)


# The arq job. The review is plain synchronous code (threads for the analysts, the
# Ollama client's own event loop), so it runs in a thread: no database connection or
# event loop is shared with the worker.
async def run_review_job(ctx: dict, run_id: str) -> str:
    settings = job_settings(ctx)
    return await asyncio.to_thread(
        run_review, UUID(run_id), get_provider(), get_embedder(), settings.agent_timeout_seconds
    )
