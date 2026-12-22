"""The review sweep (spec 08b, R11): claims runs whose lease ran out and queues their
resume, ends runs resumed twice and old runs a lease never covered, and deletes
checkpoints no running review needs. The tests call the plain functions with FakeQueue.
Every test first asserts that its setup worked (mistakes.md)."""

import asyncio
import logging
import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

import jobs.review
from agents.review_store import Lease, LeaseLost, save_review_step, start_task
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow
from jobs.queue import FakeQueue
from jobs.review import (
    claim_lost_reviews,
    end_old_reviews,
    end_spent_reviews,
    remove_orphan_checkpoints,
    sweep_review_runs,
    sweep_reviews_now,
)
from test_agent_job import job_settings, make_run_old, new_queued_review, set_run
from test_agent_loop import new_run
from test_review_loop import new_review_run
from test_review_checkpoints import all_rows
from test_review_lease import (
    LEASE_SECONDS,
    a_step,
    count_rows,
    leased_run,
    new_case,
    stop_run,
)

# The claimed lease at the defaults: one worker lock.
CLAIM_SECONDS = 760


# The "jobs" logger stops passing its lines up once a test has run the worker's startup
# (worker.set_up_job_logging); caplog reads them only when they reach the root logger.
@pytest.fixture(autouse=True)
def jobs_lines_reach_caplog(monkeypatch):
    monkeypatch.setattr(logging.getLogger("jobs"), "propagate", True)
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")


def run_row(run_id) -> AgentRunRow | None:
    with Session(engine) as session:
        return session.get(AgentRunRow, run_id)


# Seconds from the database's now() to the run's lease_until (negative: expired).
def lease_seconds_left(run_id) -> float:
    with engine.begin() as connection:
        statement = text(
            "SELECT extract(epoch FROM lease_until - now()) FROM agent_runs WHERE id = :id"
        )
        return float(connection.execute(statement, {"id": run_id}).scalar())


def make_started_long_ago(run_id, seconds: float) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_runs SET started_at = now() - :age WHERE id = :id"),
            {"id": run_id, "age": timedelta(seconds=seconds)},
        )


def messages(caplog, start: str) -> list[str]:
    found = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith(start):
            found.append(message)
    return found


def add_running_task(run_id, agent: str = "cash_flow_analyst", steps: int = 1) -> None:
    with Session(engine) as session:
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=1,
                status="running",
                steps_used=steps,
                tokens_in=100,
                tokens_out=20,
            )
        )
        session.commit()


def task_status(run_id, agent: str = "cash_flow_analyst") -> tuple:
    with Session(engine) as session:
        statement = select(AgentTaskRow).where(
            AgentTaskRow.run_id == run_id, AgentTaskRow.agent == agent
        )
        task = session.scalars(statement).one()
        return (task.status, task.stop_reason, task.finished_at is not None)


# Puts one row in each of the three checkpoint tables for the thread (plain SQL, so a
# thread with no running run can have rows too).
def insert_checkpoint_rows(thread) -> None:
    values = {"thread": str(thread), "checkpoint": uuid4().hex}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
                "VALUES (:thread, :checkpoint, '{}'::jsonb)"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO checkpoint_blobs (thread_id, channel, version, type, blob) "
                "VALUES (:thread, 'findings', '1', 'msgpack', 'x'::bytea)"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO checkpoint_writes "
                "(thread_id, checkpoint_id, task_id, idx, channel, blob) "
                "VALUES (:thread, :checkpoint, 'task', 0, 'findings', 'x'::bytea)"
            ),
            values,
        )


# ---------- (a) Claiming a lost review ----------


def test_an_expired_lease_is_claimed_once_and_its_resume_queued(caplog):
    run_id, token = leased_run(new_case(), seconds_left=-1)
    queue = FakeQueue()
    caplog.set_level(logging.INFO)

    claimed = claim_lost_reviews(job_settings(), queue)

    assert len(claimed) == 1
    run = run_row(run_id)
    assert run.lease_token != token
    assert run.claims == 1
    assert run.resumes == 0
    assert run.status == "running"
    assert lease_seconds_left(run_id) >= CLAIM_SECONDS - 5
    assert queue.enqueued_resumes == [(run_id, 1)]
    lines = messages(caplog, "review claimed:")
    assert lines == [f"review claimed: run_id={run_id} trace_id={run.trace_id} resumes=0 claim=1"]
    # The token never leaves the database (S1).
    assert str(token) not in caplog.text
    assert str(run.lease_token) not in caplog.text

    # A second sweep finds nothing to claim: the new lease runs 760 s.
    assert claim_lost_reviews(job_settings(), queue) == []
    assert run_row(run_id).claims == 1


def test_runs_that_must_not_be_claimed_are_left_alone():
    fresh, fresh_token = leased_run(new_case(), seconds_left=10)
    no_lease, no_lease_token = leased_run(new_case(), seconds_left=10)
    set_run(no_lease, lease_until=None)
    spent, spent_token = leased_run(new_case(), seconds_left=-1)
    set_run(spent, resumes=2)
    single = new_run(new_case())
    set_run(single, status="running")
    # Setup check: the spent run's lease did run out.
    assert lease_seconds_left(spent) < 0
    queue = FakeQueue()

    assert claim_lost_reviews(job_settings(), queue) == []

    assert queue.enqueued_resumes == []
    for run_id, token in [(fresh, fresh_token), (no_lease, no_lease_token), (spent, spent_token)]:
        run = run_row(run_id)
        assert (run.lease_token, run.claims) == (token, 0)
    assert run_row(single).claims == 0


def test_two_sweeps_at_the_same_moment_claim_a_run_once():
    run_id, token = leased_run(new_case(), seconds_left=-1)
    barrier = threading.Barrier(2)
    queues = [FakeQueue(), FakeQueue()]
    claimed = []

    def sweep(queue) -> None:
        barrier.wait()
        claimed.append(len(claim_lost_reviews(job_settings(), queue)))

    threads = []
    for queue in queues:
        threads.append(threading.Thread(target=sweep, args=(queue,)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(claimed) == [0, 1]
    assert run_row(run_id).claims == 1
    assert queues[0].enqueued_resumes + queues[1].enqueued_resumes == [(run_id, 1)]


def test_a_resume_that_cannot_be_queued_is_claimed_again_next_time(caplog):
    run_id, token = leased_run(new_case(), seconds_left=-1)
    queue = FakeQueue()
    queue.reachable = False
    caplog.set_level(logging.INFO)

    assert len(claim_lost_reviews(job_settings(), queue)) == 1

    run = run_row(run_id)
    assert (run.claims, run.resumes) == (1, 0)
    # The lease ran out again at once.
    assert lease_seconds_left(run_id) <= 0
    warnings = messages(caplog, "review resume not queued:")
    assert warnings == [f"review resume not queued: run_id={run_id} trace_id={run.trace_id}"]
    for record in caplog.records:
        if record.getMessage().startswith("review resume not queued:"):
            assert record.levelno == logging.WARNING

    queue.reachable = True
    assert len(claim_lost_reviews(job_settings(), queue)) == 1
    assert run_row(run_id).claims == 2
    assert queue.enqueued_resumes == [(run_id, 2)]


# Minor 4: the lease is given back only while no resume has started meanwhile.
def test_a_claim_is_not_given_back_once_a_resume_started(monkeypatch):
    run_id, token = leased_run(new_case(), seconds_left=-1)

    class ResumeStartsMeanwhile(FakeQueue):
        def enqueue_review_resume(self, given_run_id, claim):
            set_run(given_run_id, resumes=1)
            return False

    claim_lost_reviews(job_settings(), ResumeStartsMeanwhile())

    assert run_row(run_id).resumes == 1
    assert lease_seconds_left(run_id) >= CLAIM_SECONDS - 5


# ---------- (b) Ending reviews resumed twice ----------


def test_a_run_resumed_twice_whose_lease_ran_out_is_ended(caplog):
    spent, token = leased_run(new_case(), seconds_left=-1)
    set_run(spent, resumes=2, steps_used=7, tokens_in=300, tokens_out=40)
    add_running_task(spent)
    insert_checkpoint_rows(spent)
    alive, alive_token = leased_run(new_case(), seconds_left=10)
    set_run(alive, resumes=2)
    once, once_token = leased_run(new_case(), seconds_left=-1)
    set_run(once, resumes=1)
    queued = new_queued_review(new_case())
    # Setup check: the spent run has checkpoints.
    assert all_rows(spent) == (1, 1, 1)
    caplog.set_level(logging.INFO)

    ended = end_spent_reviews(job_settings())

    assert len(ended) == 1
    run = run_row(spent)
    assert (run.status, run.stop_reason, run.resumes) == ("stopped", "interrupted", 2)
    assert run.finished_at is not None
    assert run.lease_until is None
    assert task_status(spent) == ("stopped", "interrupted", True)
    assert all_rows(spent) == (0, 0, 0)
    for run_id in [alive, once, queued]:
        assert run_row(run_id).status in ("running", "queued")
    lines = messages(caplog, "agent run:")
    assert len(lines) == 1
    assert f"run_id={spent} " in lines[0]
    assert "stop_reason=interrupted steps=7 " in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None resumes=2")
    agent_lines = messages(caplog, "review agent:")
    assert len(agent_lines) == 1
    assert f"run_id={spent} " in agent_lines[0]
    assert "agent=cash_flow_analyst execution=1 status=stopped stop_reason=interrupted" in agent_lines[0]
    assert agent_lines[0].endswith("steps=1 tokens_in=100 tokens_out=20 seconds=0.0")


# ---------- (c) Ending old reviews a lease never covered ----------


def test_old_reviews_without_a_lease_are_ended_and_fresh_ones_left(caplog):
    old_queued = new_queued_review(new_case())
    make_run_old(old_queued, 1521)
    # Running with no lease, as spec 08a left its runs.
    old_running = new_review_run(new_case())
    add_running_task(old_running)
    insert_checkpoint_rows(old_running)
    make_run_old(old_running, 1521)
    fresh_queued = new_queued_review(new_case())
    make_run_old(fresh_queued, 1519)
    # A leased run whose status is old but whose lease is valid: the review sweep's own.
    leased, token = leased_run(new_case(), seconds_left=10)
    make_run_old(leased, 1521)
    caplog.set_level(logging.INFO)

    ended = end_old_reviews(job_settings())

    ended_ids = []
    for run in ended:
        ended_ids.append(run.id)
    assert sorted(ended_ids) == sorted([old_queued, old_running])
    for run_id in [old_queued, old_running]:
        run = run_row(run_id)
        assert (run.status, run.stop_reason) == ("stopped", "interrupted")
        assert run.lease_until is None
    assert task_status(old_running) == ("stopped", "interrupted", True)
    assert all_rows(old_running) == (0, 0, 0)
    assert run_row(fresh_queued).status == "queued"
    assert run_row(leased).status == "running"
    assert len(messages(caplog, "agent run:")) == 2
    assert len(messages(caplog, "review agent:")) == 1


def test_old_single_runs_are_not_the_review_sweeps():
    single = new_run(new_case())
    make_run_old(single, 100000)
    assert end_old_reviews(job_settings()) == []
    assert run_row(single).status == "queued"


# PR 13 review: a review left running overnight (the laptop slept, the worker was
# stopped) is claimed at the next start and goes on. The old backstop counted from
# started_at and ended it in the same sweep that had just claimed it.
def test_a_review_left_running_overnight_is_claimed_and_not_ended():
    run_id, token = leased_run(new_case(), seconds_left=-1)
    make_started_long_ago(run_id, 10 * 3600)
    insert_checkpoint_rows(run_id)
    # Setup check: the lease ran out, nothing claimed yet, the checkpoints are there.
    assert lease_seconds_left(run_id) < 0
    assert run_row(run_id).claims == 0
    assert all_rows(run_id) == (1, 1, 1)
    queue = FakeQueue()

    claimed, ended, removed = sweep_reviews_now(job_settings(), queue)

    assert (claimed, ended) == (1, 0)
    run = run_row(run_id)
    assert (run.status, run.claims, run.resumes) == ("running", 1, 0)
    assert queue.enqueued_resumes == [(run_id, 1)]
    assert all_rows(run_id) == (1, 1, 1)


# M4 (changed after the PR 13 review): a running review whose lease ran out after
# three claims whose resume job never started is ended, not claimed a fourth time.
# Each row: claims, resumes, seconds the lease has left, ended, claimed.
@pytest.mark.parametrize(
    "claims, resumes, seconds_left, ended, claimed",
    [
        (3, 0, -1, True, False),
        (3, 0, 10, False, False),
        (2, 0, -1, False, True),
        (4, 1, -1, True, False),
        (3, 1, -1, False, True),
    ],
)
def test_a_review_whose_claims_never_start_is_ended(
    claims, resumes, seconds_left, ended, claimed
):
    run_id, token = leased_run(new_case(), seconds_left=seconds_left)
    set_run(run_id, claims=claims, resumes=resumes)
    add_running_task(run_id)
    insert_checkpoint_rows(run_id)
    # Setup check: the lease is as the row says.
    if seconds_left < 0:
        assert lease_seconds_left(run_id) < 0
    else:
        assert lease_seconds_left(run_id) > 0
    queue = FakeQueue()

    claimed_count, ended_count, removed = sweep_reviews_now(job_settings(), queue)

    run = run_row(run_id)
    if ended:
        assert (claimed_count, ended_count) == (0, 1)
        assert (run.status, run.stop_reason) == ("stopped", "interrupted")
        assert run.claims == claims
        assert run.lease_until is None
        assert task_status(run_id) == ("stopped", "interrupted", True)
        assert all_rows(run_id) == (0, 0, 0)
    else:
        assert ended_count == 0
        assert run.status == "running"
        assert all_rows(run_id) == (1, 1, 1)
    if claimed:
        assert claimed_count == 1
        assert run.claims == claims + 1
        assert queue.enqueued_resumes == [(run_id, claims + 1)]
    else:
        assert queue.enqueued_resumes == []


# Redis down: each sweep claims, cannot queue and gives the lease back (expired at
# once). The third such claim is the third that never started, so the end step of the
# same sweep ends the run instead of leaving it for a fourth claim.
def test_a_review_that_can_never_be_queued_is_ended_at_the_third_claim():
    run_id, token = leased_run(new_case(), seconds_left=-1)
    queue = FakeQueue()
    queue.reachable = False

    for claim in [1, 2]:
        claimed, ended, removed = sweep_reviews_now(job_settings(), queue)
        assert (claimed, ended) == (1, 0)
        assert (run_row(run_id).status, run_row(run_id).claims) == ("running", claim)

    claimed, ended, removed = sweep_reviews_now(job_settings(), queue)

    assert (claimed, ended) == (1, 1)
    run = run_row(run_id)
    assert (run.status, run.stop_reason, run.claims) == ("stopped", "interrupted", 3)
    # A fourth sweep finds nothing to do.
    assert sweep_reviews_now(job_settings(), queue) == (0, 0, 0)


# Step (c) on its own (without the claim before it): an expired lease alone, or fewer
# than three claims that never started, does not end a run.
@pytest.mark.parametrize("claims, resumes", [(0, 0), (2, 0), (3, 1)])
def test_the_end_step_needs_three_claims_that_never_started(claims, resumes):
    run_id, token = leased_run(new_case(), seconds_left=-1)
    set_run(run_id, claims=claims, resumes=resumes)
    make_started_long_ago(run_id, 10 * 3600)
    # Setup check: the lease ran out.
    assert lease_seconds_left(run_id) < 0

    assert end_old_reviews(job_settings()) == []
    assert run_row(run_id).status == "running"


# ---------- S5: a guarded write and an ending sweep at the same moment ----------


# One round: a guarded save_review_step of the run's job and the sweep step "end"
# start together. Returns (the step was saved, runs the sweep ended, steps saved,
# the run's status).
def race_once(run_id, lease: Lease, end) -> tuple[bool, int, int, str]:
    start_task(run_id, "writer", 1, lease=None)
    barrier = threading.Barrier(2)
    results = {}

    def write() -> None:
        barrier.wait()
        try:
            save_review_step(run_id, "writer", 1, a_step(), 1, lease=lease)
            results["saved"] = True
        except LeaseLost:
            results["saved"] = False

    def sweep() -> None:
        barrier.wait()
        ended = 0
        for run in end(job_settings()):
            if run.id == run_id:
                ended = ended + 1
        results["ended"] = ended

    threads = [threading.Thread(target=write), threading.Thread(target=sweep)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    steps = count_rows(AgentStepRow, run_id)
    status = run_row(run_id).status
    if status == "running":
        # End the run, so the next round's sweep does not see it.
        stop_run(run_id)
    return results["saved"], results["ended"], steps, status


def test_a_write_and_the_end_of_a_spent_run_at_the_same_moment_exactly_one_wins():
    case_id = new_case()
    outcomes = []
    for _round in range(20):
        run_id, token = leased_run(case_id, seconds_left=-1)
        set_run(run_id, resumes=2)
        lease = Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)
        saved, ended, steps, status = race_once(run_id, lease, end_spent_reviews)
        if saved:
            # The write won: the step is saved, the run still running, nothing ended.
            assert (ended, steps, status) == (0, 1, "running")
        else:
            # The sweep won: the run ended, no step, the write raised LeaseLost.
            assert (ended, steps, status) == (1, 0, "stopped")
        outcomes.append(saved)
    assert len(outcomes) == 20


# Minor 7: one round for (c). Its condition needs an expired lease, so it behaves as
# (b): a write that renews the lease first makes the sweep skip the run, and a write
# after the end raises LeaseLost and saves nothing. Exactly one wins.
def test_a_write_and_the_end_of_a_run_whose_claims_never_start_exactly_one_wins():
    run_id, token = leased_run(new_case(), seconds_left=-1)
    set_run(run_id, claims=3)
    lease = Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)

    saved, ended, steps, status = race_once(run_id, lease, end_old_reviews)

    if saved:
        assert (ended, steps, status) == (0, 1, "running")
    else:
        assert (ended, steps, status) == (1, 0, "stopped")


# ---------- (d) Checkpoints that no running review needs ----------


def test_orphan_checkpoints_are_removed_and_a_running_reviews_kept():
    ended, ended_token = leased_run(new_case(), seconds_left=10)
    stop_run(ended)
    insert_checkpoint_rows(ended)
    deleted_case = new_case()
    of_deleted_case, deleted_token = leased_run(deleted_case, seconds_left=10)
    insert_checkpoint_rows(of_deleted_case)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": deleted_case})
    single = new_run(new_case())
    insert_checkpoint_rows(single)
    running, running_token = leased_run(new_case(), seconds_left=10)
    insert_checkpoint_rows(running)
    queued = new_queued_review(new_case())
    insert_checkpoint_rows(queued)
    # Setup check: the run of the deleted case is gone, its rows are not.
    assert run_row(of_deleted_case) is None
    assert all_rows(of_deleted_case) == (1, 1, 1)

    assert remove_orphan_checkpoints() == 3

    for thread in [ended, of_deleted_case, single]:
        assert all_rows(thread) == (0, 0, 0)
    assert all_rows(running) == (1, 1, 1)
    assert all_rows(queued) == (1, 1, 1)


# ---------- (e) The whole sweep and its summary line ----------


def test_the_sweep_writes_one_summary_line(caplog):
    claimable, token = leased_run(new_case(), seconds_left=-1)
    spent, spent_token = leased_run(new_case(), seconds_left=-1)
    set_run(spent, resumes=2)
    orphan = new_run(new_case())
    insert_checkpoint_rows(orphan)
    queue = FakeQueue()
    caplog.set_level(logging.INFO)

    assert sweep_reviews_now(job_settings(), queue) == (1, 1, 1)

    assert queue.enqueued_resumes == [(claimable, 1)]
    lines = messages(caplog, "Review sweep:")
    assert lines == ["Review sweep: claimed 1, ended 1, removed checkpoints of 1 threads."]


def test_a_sweep_with_nothing_to_do_writes_no_line(caplog):
    leased_run(new_case(), seconds_left=10)
    caplog.set_level(logging.INFO)
    assert sweep_reviews_now(job_settings(), FakeQueue()) == (0, 0, 0)
    assert messages(caplog, "Review sweep:") == []


def test_a_failing_step_does_not_stop_the_others(monkeypatch, caplog):
    spent, token = leased_run(new_case(), seconds_left=-1)
    set_run(spent, resumes=2)

    def failing_claim(settings, queue):
        raise RuntimeError("the database said something with page text")

    monkeypatch.setattr(jobs.review, "claim_lost_reviews", failing_claim)
    caplog.set_level(logging.INFO)

    assert sweep_reviews_now(job_settings(), FakeQueue()) == (0, 1, 0)

    assert run_row(spent).status == "stopped"
    assert "The review sweep step claim failed: RuntimeError" in caplog.text
    assert "page text" not in caplog.text


def test_the_cron_job_uses_the_real_queue(monkeypatch):
    run_id, token = leased_run(new_case(), seconds_left=-1)
    queue = FakeQueue()

    def give_queue():
        return queue

    monkeypatch.setattr(jobs.review, "RedisQueue", give_queue)
    assert asyncio.run(sweep_review_runs({"settings": job_settings()})) == 1
    assert queue.enqueued_resumes == [(run_id, 1)]
