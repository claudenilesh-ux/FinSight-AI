# The endpoint that starts a multi-agent review of a case (spec 08a, R1).
#
# Like starting a single run (routes/agent_runs.py), it only inserts a "queued" run of
# kind "review" and puts the job "run_review" on the queue: the team of agents runs in
# the worker (jobs/review.py). The web app reads the run through the agent-runs routes,
# which show runs of both kinds.
#
# A plain "def" route: FastAPI runs it in a thread, and queuing uses asyncio.run there.

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from agents.loop import write_run_line
from agents.review_store import end_review_run, review_totals
from database.connection import DbSession
from jobs.queue import JobQueue
from routes.agent_runs import QUEUE_NOT_REACHABLE, insert_run, run_fields
from routes.cases import get_case
from routes.common import reject_body
from validations.agent import AgentRun

router = APIRouter(prefix="/cases/{case_id}/review-runs")


# The queue could not be reached: nothing would ever run the review, so it ends at once
# with "queue_unavailable" and its one "agent run:" line.
# The run never started, so its time is 0 seconds.
def end_unqueued_review(case_id: UUID, run_id: UUID, trace_id: str) -> None:
    # A queued run has no lease yet (spec 08b).
    end_review_run(run_id, "queue_unavailable", None, None, lease=None)
    totals = review_totals(run_id)
    write_run_line(case_id, run_id, trace_id, "queue_unavailable", totals, 0.0, kind="review")


@router.post(
    "",
    response_model=AgentRun,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(reject_body)],
)
def start_review_run(case_id: UUID, session: DbSession, queue: JobQueue) -> AgentRun:
    # Step 1: the case. This stops with 404 "Case not found" if it does not exist.
    get_case(case_id, session)

    # Step 2: the queued review (409 when a run of either kind is queued or running).
    run = insert_run(session, case_id, "review", "review_run_started")

    # Step 3: the job, with the job id "review-run:<run id>".
    if not queue.enqueue_review_run(run.id):
        end_unqueued_review(case_id, run.id, run.trace_id)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=QUEUE_NOT_REACHABLE)

    # Not read again from the database: the case may be deleted by now (spec 19).
    return AgentRun(**run_fields(run, None))
