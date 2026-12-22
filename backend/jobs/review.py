# The multi-agent review's background job and its sweep (spec 08a R13; spec 08b).
#
# The API inserts a "queued" review run and puts the job "run_review" on the queue
# (routes/review_runs.py). The worker runs it here, in a thread.
#
# A FIRST job (claim None):
#   0. job_start = the review clock, before anything else (S6)
#   1. load the run; a run that is gone (its case was deleted) -> "gone"
#   2. the run is not "queued": "running" belongs to another job -> "not_mine";
#      anything else -> "skipped"
#   3. mark it "running" with a new lease token (made by the database)
#   4. run the graph with the guarded checkpointer, from {"case_id": <case id>}
#   5. end the run with the graph's stop reason (on "completed" with its memo)
#
# A RESUME job (claim n, queued by the review sweep below):
#   0. and 1. as above
#   2. the run is not "running" -> "skipped"
#   3. the run's claim number is not n -> "not_mine" (a newer claim owns the run)
#   4. count the resume; only now the job learns the lease token, from the database
#   5. one "review resumed:" line and one "review agent:" line per interrupted task
#   6. read the saved state; check that it belongs to this run's case (hard rule 5);
#      then go on from the last checkpoint
#   7. end the run as in a first job
#
# Every write of the job carries its lease (agents/review_store.py). When another job
# took the run over, the next write raises LeaseLost and the job changes nothing more.
#
# The review sweep (every minute and at worker start) claims runs whose lease ran out
# and queues their resume job, ends runs that were already resumed twice, ends old runs
# a lease never covered, and deletes checkpoints that no running review needs.

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, not_, or_, select, update
from sqlalchemy.orm import Session

from agents import review_loop
from agents.loop import write_run_line
from agents.review_agents import GRAPH_STEP_LIMIT, MOST_RESUMES
from agents.review_checkpoints import (
    delete_checkpoints,
    delete_orphan_checkpoints,
    open_checkpointer,
)
from agents.review_graph import (
    ReviewNodes,
    build_review_graph,
    invoke_graph,
    memo_sections_of,
    read_saved_state,
)
from agents.review_store import (
    Lease,
    LeaseLost,
    count_resume,
    end_review_run,
    load_review_claim,
    mark_review_running,
    review_totals,
)
from agents.store import RunInfo, RunTotals, load_run
from ai.providers import Embedder, Provider, get_embedder, get_provider
from database.connection import engine
from database.tables import AgentRunRow, AgentTaskRow
from jobs.agent import job_settings
from jobs.queue import RedisQueue
from jobs.settings import JobSettings
from jobs.time_limits import review_claim_seconds, review_lease_seconds, worker_lock_seconds

logger = logging.getLogger("ai.agent")
sweep_logger = logging.getLogger("jobs")


# The graph's config (spec 08b, R6 (f)): the thread is the run id, at most 25
# supersteps, and the three analysts at once.
def graph_config(run_id: UUID) -> dict:
    return {
        "configurable": {"thread_id": str(run_id)},
        "recursion_limit": GRAPH_STEP_LIMIT,
        "max_concurrency": 3,
    }


# The initial state of a graph that starts from the beginning: only the case id, built
# from the run row (S3: read back only by the resume's case check).
def first_state(run: RunInfo) -> dict:
    return {"case_id": str(run.case_id)}


@dataclass
class ReviewJob:
    """One job of one review run, once it may work on the run."""

    run: RunInfo
    # The job's right to write the run (spec 08b).
    lease: Lease
    # How many times the run has been resumed, this job included (0 for a first job).
    resumes: int
    # When the job started, on the real clock (the "agent run:" line's seconds).
    started_real: float


class CaseCheckFailed(Exception):
    """The saved state does not belong to the run's case (S3)."""


# ---------- Log lines ----------


# Writes the run's one "agent run:" line, with the totals read from the run row.
def log_review_end(job: ReviewJob, reason: str, stopped_agent) -> None:
    seconds = time.monotonic() - job.started_real
    totals = review_totals(job.run.id)
    write_run_line(
        job.run.case_id,
        job.run.id,
        job.run.trace_id,
        reason,
        totals,
        seconds,
        kind="review",
        stopped_agent=stopped_agent,
        resumes=job.resumes,
    )


# The "review agent:" line of a task ended "interrupted" by a resume or by the sweep
# (spec 08b, R15): 08a's format, its row's counts, 0 seconds (nobody saw it work).
#   task  (agent, execution, steps_used, tokens_in, tokens_out)
def log_interrupted_task(run_id, trace_id, task: tuple) -> None:
    agent, execution, steps_used, tokens_in, tokens_out = task
    logger.info(
        "review agent: run_id=%s trace_id=%s agent=%s execution=%d status=stopped "
        "stop_reason=interrupted steps=%d tokens_in=%d tokens_out=%d seconds=0.0",
        run_id,
        trace_id,
        agent,
        execution,
        steps_used,
        tokens_in,
        tokens_out,
    )


def log_lease_lost(run: RunInfo) -> None:
    logger.warning("review lease lost: run_id=%s trace_id=%s", run.id, run.trace_id)


# Only the type of the error: its message could hold document text.
def log_review_failed(run: RunInfo, error: BaseException) -> None:
    logger.error(
        "review run failed: run_id=%s trace_id=%s error=%s",
        run.id,
        run.trace_id,
        type(error).__name__,
    )


# ---------- Starting a job ----------


# Steps 2 and 3 of a first job. Returns (the job, None), or (None, what the job did).
def start_first_job(run: RunInfo, started_real: float) -> tuple[ReviewJob | None, str | None]:
    if run.status == "running":
        # Spec 08b: a running run belongs to whoever holds its lease; the lease and the
        # review sweep decide whether its worker died. Nothing is changed.
        return None, "not_mine"
    if run.status != "queued":
        return None, "skipped"
    lease_seconds = review_lease_seconds()
    token = mark_review_running(run.id, lease_seconds)
    if token is None:
        return None, "skipped"
    lease = Lease(run_id=run.id, token=token, seconds=lease_seconds)
    return ReviewJob(run=run, lease=lease, resumes=0, started_real=started_real), None


# Steps 2 to 5 of a resume job. Returns (the job, None), or (None, what the job did).
def start_resume_job(
    run: RunInfo, claim: int, started_real: float
) -> tuple[ReviewJob | None, str | None]:
    if run.status != "running":
        return None, "skipped"
    claim_row = load_review_claim(run.id)
    if claim_row is None:
        return None, "gone"
    status, claims, resumes, token = claim_row
    if claims != claim:
        # A newer claim owns the run (or this job is a stale copy).
        return None, "not_mine"

    # Step 4: count the resume. The lease token comes from the database, and only
    # because the claim number matched (S1).
    lease_seconds = review_lease_seconds()
    lease, ended_tasks = count_resume(run.id, claim, lease_seconds)
    if lease is None:
        answer = explain_refused_resume(run, claim, lease_seconds, started_real)
        return None, answer

    # The resume was counted by exactly one: the claim number still matched, and only
    # the job of this claim counts it.
    resumes = resumes + 1
    job = ReviewJob(run=run, lease=lease, resumes=resumes, started_real=started_real)

    # Step 5: the log lines.
    logger.info(
        "review resumed: run_id=%s trace_id=%s resume=%d interrupted_tasks=%d",
        run.id,
        run.trace_id,
        resumes,
        len(ended_tasks),
    )
    for task in ended_tasks:
        log_interrupted_task(run.id, run.trace_id, task)
    return job, None


# count_resume changed nothing (M2): find out why from the run row as it is now.
def explain_refused_resume(
    run: RunInfo, claim: int, lease_seconds: float, started_real: float
) -> str:
    claim_row = load_review_claim(run.id)
    if claim_row is None:
        return "gone"
    status, claims, resumes, token = claim_row
    if status != "running":
        return "skipped"
    if claims != claim:
        return "not_mine"
    if resumes < MOST_RESUMES:
        # Should not happen: the row matches every condition of count_resume.
        return "not_mine"

    # Resumed twice already: the run ends "interrupted". The claim number still
    # matched, so the token on the row is this claim's.
    lease = Lease(run_id=run.id, token=token, seconds=lease_seconds)
    job = ReviewJob(run=run, lease=lease, resumes=resumes, started_real=started_real)
    running_tasks = running_tasks_of(run.id)
    if not end_review_run(run.id, "interrupted", None, None, lease=lease):
        # A newer claim came in between.
        return "not_mine"
    for task in running_tasks:
        log_interrupted_task(run.id, run.trace_id, task)
    log_review_end(job, "interrupted", None)
    return "interrupted"


# The run's tasks still "running", as (agent, execution, steps_used, tokens_in,
# tokens_out), for their "review agent:" lines.
def running_tasks_of(run_id: UUID) -> list:
    statement = (
        select(
            AgentTaskRow.agent,
            AgentTaskRow.execution,
            AgentTaskRow.steps_used,
            AgentTaskRow.tokens_in,
            AgentTaskRow.tokens_out,
        )
        .where(AgentTaskRow.run_id == run_id, AgentTaskRow.status == "running")
        .order_by(AgentTaskRow.agent, AgentTaskRow.execution)
    )
    tasks = []
    with Session(engine) as session:
        for row in session.execute(statement):
            tasks.append(tuple(row))
    return tasks


# ---------- The graph ----------


# Runs the graph to its end with the guarded checkpointer and returns the final state.
# The checkpoint connection is closed in every case, also on an error.
#   deadline   job_start + the review's time (S6)
#   resuming   True for a resume job: go on from the last checkpoint
def run_graph(
    job: ReviewJob, provider: Provider, embedder: Embedder, deadline: float, resuming: bool
) -> dict:
    run = job.run
    config = graph_config(run.id)
    with open_checkpointer(job.lease) as checkpointer:
        nodes = ReviewNodes(
            provider, embedder, run.id, run.case_id, deadline, run.trace_id, lease=job.lease
        )
        graph = build_review_graph(nodes, checkpointer)
        if not resuming:
            return invoke_graph(graph, first_state(run), config)
        return resume_graph(graph, run, config)


# Step 6 of a resume job: the saved state decides where the graph goes on.
def resume_graph(graph, run: RunInfo, config: dict) -> dict:
    saved = read_saved_state(graph, config)
    own_case = str(run.case_id)
    saved_case = None
    if saved.values is not None:
        saved_case = saved.values.get("case_id")

    # Nothing was saved before the crash: start from the beginning.
    if saved.created_at is None:
        return invoke_graph(graph, first_state(run), config)

    # Only the input was saved (step -1, M3). Such a snapshot looks like an ended graph,
    # so it is treated as "no checkpoint"; but a case id in it must still be ours.
    if saved_step(saved) == -1:
        if saved_case is not None and saved_case != own_case:
            raise CaseCheckFailed()
        return invoke_graph(graph, first_state(run), config)

    # The case check (S3): a different or missing case id stops the run.
    if saved_case != own_case:
        raise CaseCheckFailed()

    # The graph had ended before the run row was ended: its final state is saved.
    if len(saved.next) == 0:
        return saved.values
    return invoke_graph(graph, None, config)


# The superstep number of a saved snapshot (-1 for the input only).
def saved_step(saved) -> int | None:
    if saved.metadata is None:
        return None
    return saved.metadata.get("step")


# ---------- Ending a job ----------


# Ends the run with the graph's stop reason. Returns the reason, or what happened when
# the run could not be ended here.
def end_after_graph(job: ReviewJob, state: dict) -> str:
    reason = state.get("stop_reason")
    if reason is None:
        # Every path to END sets a reason; a graph that did not is a bug.
        raise ValueError("The graph ended without a stop reason.")
    stopped_agent = state.get("stopped_agent")
    memo_sections = None
    if reason == "completed":
        memo_sections = memo_sections_of(state)

    if end_review_run(job.run.id, reason, stopped_agent, memo_sections, lease=job.lease):
        log_review_end(job, reason, stopped_agent)
        return reason
    return explain_not_ended(job)


# end_review_run answered False: the run is gone, another job holds it, or it ended.
def explain_not_ended(job: ReviewJob) -> str:
    claim_row = load_review_claim(job.run.id)
    if claim_row is None:
        return "gone"
    status = claim_row[0]
    if status == "running":
        # Still running, so with another job's token.
        log_lease_lost(job.run)
        return "lease_lost"
    current = load_run(job.run.id)
    if current is None:
        return "gone"
    return current.stop_reason


# Any exception in the graph or at the end (R10, M1), in this order:
#   (i)   the run is gone -> "gone" (a deleted run also makes a guarded write fail)
#   (ii)  the lease was lost -> one warning, "lease_lost", nothing changed
#   (iii) else the run ends "error", guarded by the lease
def end_after_exception(job: ReviewJob, error: Exception) -> str:
    run = job.run
    try:
        claim_row = load_review_claim(run.id)
    except Exception as read_error:
        log_review_failed(run, error)
        log_not_ended(run, read_error)
        return "error"
    if claim_row is None:
        return "gone"

    status = claim_row[0]
    token = claim_row[3]
    lease_lost = isinstance(error, LeaseLost)
    if status == "running" and token != job.lease.token:
        lease_lost = True
    if lease_lost:
        log_lease_lost(run)
        return "lease_lost"

    log_review_failed(run, error)
    return end_after_error(job)


# Ends the run "error" if this job still holds it. If even that fails (the database is
# down), the lease runs out and the review sweep takes the run over.
def end_after_error(job: ReviewJob) -> str:
    try:
        if end_review_run(job.run.id, "error", None, None, lease=job.lease):
            log_review_end(job, "error", None)
            return "error"
        return explain_not_ended(job)
    except Exception as error:
        log_not_ended(job.run, error)
    return "error"


def log_not_ended(run: RunInfo, error: Exception) -> None:
    logger.error(
        "review run could not be ended: run_id=%s trace_id=%s error=%s",
        run.id,
        run.trace_id,
        type(error).__name__,
    )


# ---------- The job ----------


# The whole job for one review run. A plain function, so the tests can call it.
#   claim  None for the first job; the claim number of a resume job (spec 08b)
# Returns the run's stop reason, or "gone", "skipped", "not_mine", "interrupted" or
# "lease_lost".
def run_review(
    run_id: UUID,
    provider: Provider,
    embedder: Embedder,
    timeout_seconds: float,
    claim: int | None = None,
) -> str:
    # Step 0 (S6): every job has its own time, counted from its very start, so the work
    # before the graph is inside it.
    job_start = review_loop.now()
    started_real = time.monotonic()

    # Step 1: the run.
    run = load_run(run_id)
    if run is None:
        return "gone"

    # Steps 2 to 5: may this job work on the run?
    resuming = claim is not None
    if resuming:
        job, answer = start_resume_job(run, claim, started_real)
    else:
        job, answer = start_first_job(run, started_real)
    if job is None:
        return answer

    # The graph and the end; any error is handled by end_after_exception.
    deadline = job_start + timeout_seconds
    try:
        state = run_graph(job, provider, embedder, deadline, resuming)
        return end_after_graph(job, state)
    except CaseCheckFailed:
        logger.error("review case check failed: run_id=%s trace_id=%s", run.id, run.trace_id)
        return end_after_error(job)
    except Exception as error:
        return end_after_exception(job, error)


# The arq job. The review is plain synchronous code (threads for the analysts, the
# Ollama client's own event loop), so it runs in a thread: no database connection or
# event loop is shared with the worker.
#   claim  the resume's claim number (an int), or None for the first job; never a
#          lease token (S1): arq writes every job's arguments in its log
async def run_review_job(ctx: dict, run_id: str, claim: int | None = None) -> str:
    settings = job_settings(ctx)
    return await asyncio.to_thread(
        run_review,
        UUID(run_id),
        get_provider(),
        get_embedder(),
        settings.agent_timeout_seconds,
        claim,
    )


# ---------- The review sweep (spec 08b, R11) ----------


# A claim whose resume job never started counts no resume, so "claims - resumes" is the
# number of claims whose job never started (lost in the queue, Redis down). After three
# such claims the sweep stops claiming the run and ends it (M4, changed after the PR 13
# review): without this limit a run whose resume jobs are always lost is claimed forever.
MOST_CLAIMS_WITHOUT_START = 3


# True (as SQL) for a review run that has had MOST_CLAIMS_WITHOUT_START claims whose
# resume job never started.
def too_many_claims_without_start():
    claims_without_start = AgentRunRow.claims - AgentRunRow.resumes
    return claims_without_start >= MOST_CLAIMS_WITHOUT_START


# (a) Claims every running review whose lease ran out (its worker died), with a new
# token, the next claim number and a long lease (one worker lock, M4), and queues its
# resume job. A run with too many claims that never started is not claimed: step (c)
# ends it. One UPDATE, so two sweeps at the same moment claim a run once. The token
# is not returned (S1). Returns the claimed runs (id, claims, trace_id, resumes).
def claim_lost_reviews(settings: JobSettings, queue) -> list:
    claim_seconds = review_claim_seconds(settings)
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.kind == "review",
            AgentRunRow.status == "running",
            AgentRunRow.resumes < MOST_RESUMES,
            AgentRunRow.lease_until < func.now(),
            not_(too_many_claims_without_start()),
        )
        .values(
            lease_token=func.gen_random_uuid(),
            claims=AgentRunRow.claims + 1,
            lease_until=func.now() + timedelta(seconds=claim_seconds),
        )
        .returning(AgentRunRow.id, AgentRunRow.claims, AgentRunRow.trace_id, AgentRunRow.resumes)
        .execution_options(synchronize_session=False)
    )
    with Session(engine) as session:
        claimed = list(session.execute(statement))
        session.commit()

    for run in claimed:
        sweep_logger.info(
            "review claimed: run_id=%s trace_id=%s resumes=%d claim=%d",
            run.id,
            run.trace_id,
            run.resumes,
            run.claims,
        )
        if not queue.enqueue_review_resume(run.id, run.claims):
            sweep_logger.warning(
                "review resume not queued: run_id=%s trace_id=%s", run.id, run.trace_id
            )
            give_claim_back(run.id, run.claims, run.resumes)
    return claimed


# The resume job could not be queued (Redis down): the lease runs out at once, so the
# next sweep claims the run again. Only while the claim is still this one and no
# resume started meanwhile (Minor 4). No resume is counted.
def give_claim_back(run_id: UUID, claim: int, resumes: int) -> None:
    statement = (
        update(AgentRunRow)
        .where(
            AgentRunRow.id == run_id,
            AgentRunRow.claims == claim,
            AgentRunRow.resumes == resumes,
        )
        .values(lease_until=func.now())
        .execution_options(synchronize_session=False)
    )
    with Session(engine) as session:
        session.execute(statement)
        session.commit()


# The columns an ended run returns: what its "agent run:" line needs.
ENDED_RUN_COLUMNS = (
    AgentRunRow.id,
    AgentRunRow.case_id,
    AgentRunRow.trace_id,
    AgentRunRow.resumes,
    AgentRunRow.steps_used,
    AgentRunRow.step_budget,
    AgentRunRow.tokens_in,
    AgentRunRow.tokens_out,
    AgentRunRow.model,
    AgentRunRow.prompt_version,
)


# Ends the review runs that match "condition" as "interrupted", in ONE transaction:
# the runs (one UPDATE ... RETURNING), their running tasks and their checkpoints.
# Then writes the log lines. Returns the ended runs.
# PostgreSQL re-checks the condition on the newest row after waiting for a row lock, so
# a guarded write that renewed the lease first makes this skip the run (S5).
def end_reviews_where(condition) -> list:
    statement = (
        update(AgentRunRow)
        .where(AgentRunRow.kind == "review", condition)
        .values(
            status="stopped",
            stop_reason="interrupted",
            finished_at=func.now(),
            status_changed_at=func.now(),
            lease_until=None,
        )
        .returning(*ENDED_RUN_COLUMNS)
        .execution_options(synchronize_session=False)
    )
    with Session(engine) as session:
        ended = list(session.execute(statement))
        ended_tasks = []
        for run in ended:
            for task in end_tasks_of(session, run.id):
                ended_tasks.append((run, task))
            delete_checkpoints(session, run.id)
        session.commit()

    for run in ended:
        log_swept_review(run)
    for run, task in ended_tasks:
        log_interrupted_task(run.id, run.trace_id, task)
    return ended


# Ends the running tasks of one run as "interrupted" and returns them as
# (agent, execution, steps_used, tokens_in, tokens_out).
def end_tasks_of(session: Session, run_id: UUID) -> list:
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
    tasks = []
    for row in session.execute(statement):
        tasks.append(tuple(row))
    return tasks


# The "agent run:" line of a review the sweep ended. The sweep never saw it work, so
# its time is 0 seconds.
def log_swept_review(run) -> None:
    totals = RunTotals(
        steps_used=run.steps_used,
        step_budget=run.step_budget,
        tokens_in=run.tokens_in,
        tokens_out=run.tokens_out,
        model=run.model,
        prompt_version=run.prompt_version,
    )
    write_run_line(
        run.case_id,
        run.id,
        run.trace_id,
        "interrupted",
        totals,
        0.0,
        kind="review",
        stopped_agent=None,
        resumes=run.resumes,
    )


# (b) Ends the running reviews whose lease ran out after they were resumed twice
# (S5): their worker died a third time.
def end_spent_reviews(settings: JobSettings) -> list:
    condition = and_(
        AgentRunRow.status == "running",
        AgentRunRow.resumes >= MOST_RESUMES,
        AgentRunRow.lease_until < func.now(),
    )
    return end_reviews_where(condition)


# (c) Ends old reviews (S5, M4):
#   - queued runs, and runs left "running" with no lease (from before spec 08b), whose
#     status has not changed for 2 x the worker lock (spec 07's rule)
#   - running reviews whose lease ran out after MOST_CLAIMS_WITHOUT_START claims whose
#     resume job never started (changed after the PR 13 review: the old backstop
#     counted from started_at and ended a run the same sweep had just claimed). A run
#     claimed in this sweep has a fresh lease, so this never ends it.
def end_old_reviews(settings: JobSettings) -> list:
    lock_seconds = worker_lock_seconds(settings)
    lost_cutoff = func.now() - timedelta(seconds=2 * lock_seconds)

    never_leased = or_(
        AgentRunRow.status == "queued",
        and_(AgentRunRow.status == "running", AgentRunRow.lease_until.is_(None)),
    )
    lost = and_(never_leased, AgentRunRow.status_changed_at < lost_cutoff)
    claims_never_start = and_(
        AgentRunRow.status == "running",
        AgentRunRow.lease_until < func.now(),
        too_many_claims_without_start(),
    )
    return end_reviews_where(or_(lost, claims_never_start))


# (d) Deletes the checkpoints of threads that are not a queued or running review run
# (ended runs, runs of deleted cases). Returns the number of threads removed.
def remove_orphan_checkpoints() -> int:
    with Session(engine) as session:
        removed = delete_orphan_checkpoints(session)
        session.commit()
    return removed


# Runs one step of the sweep. A failure is logged by its type and does not stop the
# other steps. Returns the step's count (0 on a failure).
def sweep_step(name: str, step, *arguments) -> int:
    try:
        result = step(*arguments)
    except Exception as error:
        sweep_logger.warning(
            "The review sweep step %s failed: %s", name, type(error).__name__
        )
        return 0
    if isinstance(result, int):
        return result
    return len(result)


# The whole review sweep, as plain code (the tests call it with a FakeQueue).
# Returns (claimed, ended, threads whose checkpoints were removed).
def sweep_reviews_now(settings: JobSettings, queue) -> tuple[int, int, int]:
    claimed = sweep_step("claim", claim_lost_reviews, settings, queue)
    ended_spent = sweep_step("end_spent", end_spent_reviews, settings)
    ended_old = sweep_step("end_old", end_old_reviews, settings)
    removed = sweep_step("checkpoints", remove_orphan_checkpoints)
    ended = ended_spent + ended_old
    if claimed > 0 or ended > 0 or removed > 0:
        sweep_logger.info(
            "Review sweep: claimed %d, ended %d, removed checkpoints of %d threads.",
            claimed,
            ended,
            removed,
        )
    return claimed, ended, removed


# The cron job (every minute, and once at worker start). Returns the number of runs it
# claimed or ended.
async def sweep_review_runs(ctx: dict) -> int:
    settings = job_settings(ctx)
    claimed, ended, removed = await asyncio.to_thread(sweep_reviews_now, settings, RedisQueue())
    return claimed + ended
