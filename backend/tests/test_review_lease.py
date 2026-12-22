"""The lease of a review run in the store (spec 08b, R7).

Only the job that holds the run's current lease token may write the run. Every write
renews the lease in the same transaction as the write itself, so a job whose run was
claimed by another job writes nothing. The run rows are inserted here directly."""

import threading
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from agents.review_agents import REVIEW_MOST_STEPS
from agents.review_store import (
    Lease,
    LeaseLost,
    count_resume,
    end_review_run,
    end_task,
    load_review_claim,
    mark_review_running,
    save_review_step,
    skip_task,
    start_task,
    steps_spent,
)
from agents.store import StepRecord
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow, CaseRow

LEASE_SECONDS = 150

# ---------- Helpers (also used by test_review_checkpoints.py) ----------


def new_case() -> UUID:
    with Session(engine) as session:
        case = CaseRow(
            company_name="Dubai Star Trading LLC",
            requested_amount=Decimal("2500000.00"),
            currency="AED",
            loan_months=36,
            interest_rate=Decimal("8.00"),
        )
        session.add(case)
        session.commit()
        return case.id


# A running review run whose lease runs out "seconds_left" from now (negative: expired).
# Returns the run id and the lease token.
def leased_run(case_id: UUID, seconds_left: float = 10) -> tuple[UUID, UUID]:
    token = uuid4()
    with Session(engine) as session:
        run = AgentRunRow(
            case_id=case_id,
            kind="review",
            status="running",
            trace_id=uuid4().hex,
            step_budget=REVIEW_MOST_STEPS,
            started_at=func.now(),
            lease_token=token,
        )
        session.add(run)
        session.commit()
        run_id = run.id
    set_lease_until(run_id, seconds_left)
    return run_id, token


def set_lease_until(run_id: UUID, seconds_from_now: float) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_runs SET lease_until = now() + make_interval(secs => :s) "
                "WHERE id = :id"
            ),
            {"s": seconds_from_now, "id": run_id},
        )


def lease_until_of(run_id: UUID) -> datetime:
    with Session(engine) as session:
        return session.get(AgentRunRow, run_id).lease_until


# The token a claiming sweep would write: another job owns the run now.
def change_token(run_id: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_runs SET lease_token = gen_random_uuid() WHERE id = :id"),
            {"id": run_id},
        )


def stop_run(run_id: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_runs SET status = 'stopped', stop_reason = 'interrupted', "
                "finished_at = now() WHERE id = :id"
            ),
            {"id": run_id},
        )


def a_step(number: int = 1) -> StepRecord:
    return StepRecord(number, "get_ratios", {}, "ok", True, {}, 10, 2, 1, 5)


def count_rows(table, run_id: UUID) -> int:
    with Session(engine) as session:
        statement = select(func.count()).select_from(table).where(table.run_id == run_id)
        return session.scalar(statement)


def task_rows(run_id: UUID) -> list[tuple]:
    with Session(engine) as session:
        statement = (
            select(
                AgentTaskRow.agent,
                AgentTaskRow.execution,
                AgentTaskRow.status,
                AgentTaskRow.stop_reason,
                AgentTaskRow.steps_used,
            )
            .where(AgentTaskRow.run_id == run_id)
            .order_by(AgentTaskRow.agent, AgentTaskRow.execution)
        )
        rows = []
        for row in session.execute(statement):
            rows.append(tuple(row))
        return rows


def run_counts(run_id: UUID) -> tuple:
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        return (run.steps_used, run.tokens_in, run.tokens_out)


@pytest.fixture
def run_and_lease():
    run_id, token = leased_run(new_case())
    return run_id, Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)


# ---------- Each guarded write with a valid lease ----------


def test_start_task_with_a_valid_lease_writes_and_renews(run_and_lease):
    run_id, lease = run_and_lease
    before = lease_until_of(run_id)
    assert start_task(run_id, "writer", 1, lease=lease) == 1
    assert task_rows(run_id) == [("writer", 1, "running", None, 0)]
    assert lease_until_of(run_id) > before


def test_skip_task_with_a_valid_lease_writes_and_renews(run_and_lease):
    run_id, lease = run_and_lease
    before = lease_until_of(run_id)
    assert skip_task(run_id, "cash_flow_analyst", lease=lease) == 1
    assert task_rows(run_id) == [("cash_flow_analyst", 1, "skipped", "skipped", 0)]
    assert lease_until_of(run_id) > before


def test_end_task_with_a_valid_lease_writes_and_renews(run_and_lease):
    run_id, lease = run_and_lease
    start_task(run_id, "writer", 1, lease=None)
    before = lease_until_of(run_id)
    assert end_task(run_id, "writer", 1, "completed", lease=lease) is True
    assert task_rows(run_id) == [("writer", 1, "completed", "completed", 0)]
    assert lease_until_of(run_id) > before


def test_save_review_step_with_a_valid_lease_writes_and_renews(run_and_lease):
    run_id, lease = run_and_lease
    start_task(run_id, "writer", 1, lease=None)
    before = lease_until_of(run_id)
    save_review_step(run_id, "writer", 1, a_step(), 1, lease=lease)
    assert count_rows(AgentStepRow, run_id) == 1
    assert run_counts(run_id) == (1, 10, 2)
    assert lease_until_of(run_id) > before


def test_the_lease_moves_about_its_length_ahead(run_and_lease):
    run_id, lease = run_and_lease
    start_task(run_id, "writer", 1, lease=lease)
    with Session(engine) as session:
        seconds = session.scalar(
            text("SELECT extract(epoch FROM lease_until - now()) FROM agent_runs WHERE id = :id"),
            {"id": run_id},
        )
    assert LEASE_SECONDS - 2 <= float(seconds) <= LEASE_SECONDS + 2


# ---------- Each guarded write with a lost lease (one test per function) ----------

LOSE_LEASE = {"another token": change_token, "run stopped": stop_run}


@pytest.mark.parametrize("how", LOSE_LEASE)
def test_start_task_with_a_lost_lease_writes_nothing(run_and_lease, how):
    run_id, lease = run_and_lease
    LOSE_LEASE[how](run_id)
    with pytest.raises(LeaseLost):
        start_task(run_id, "writer", 1, lease=lease)
    assert task_rows(run_id) == []


@pytest.mark.parametrize("how", LOSE_LEASE)
def test_skip_task_with_a_lost_lease_writes_nothing(run_and_lease, how):
    run_id, lease = run_and_lease
    LOSE_LEASE[how](run_id)
    with pytest.raises(LeaseLost):
        skip_task(run_id, "cash_flow_analyst", lease=lease)
    assert task_rows(run_id) == []


@pytest.mark.parametrize("how", LOSE_LEASE)
def test_end_task_with_a_lost_lease_writes_nothing(run_and_lease, how):
    run_id, lease = run_and_lease
    start_task(run_id, "writer", 1, lease=None)
    LOSE_LEASE[how](run_id)
    with pytest.raises(LeaseLost):
        end_task(run_id, "writer", 1, "completed", lease=lease)
    assert task_rows(run_id) == [("writer", 1, "running", None, 0)]


@pytest.mark.parametrize("how", LOSE_LEASE)
def test_save_review_step_with_a_lost_lease_writes_nothing(run_and_lease, how):
    run_id, lease = run_and_lease
    start_task(run_id, "writer", 1, lease=None)
    LOSE_LEASE[how](run_id)
    with pytest.raises(LeaseLost):
        save_review_step(run_id, "writer", 1, a_step(), 1, lease=lease)
    assert count_rows(AgentStepRow, run_id) == 0
    assert run_counts(run_id) == (0, 0, 0)
    assert task_rows(run_id) == [("writer", 1, "running", None, 0)]


def test_lease_lost_has_a_fixed_message():
    assert str(LeaseLost()) == "The run's lease belongs to another job."


# ---------- The lease is a required keyword (S4) ----------


def call_start_task(run_id):
    start_task(run_id, "writer", 1)


def call_skip_task(run_id):
    skip_task(run_id, "writer")


def call_end_task(run_id):
    end_task(run_id, "writer", 1, "completed")


def call_save_review_step(run_id):
    save_review_step(run_id, "writer", 1, a_step(), 1)


def call_end_review_run(run_id):
    end_review_run(run_id, "error", None, None)


@pytest.mark.parametrize(
    "call",
    [call_start_task, call_skip_task, call_end_task, call_save_review_step, call_end_review_run],
)
def test_a_review_write_without_a_lease_is_a_type_error(call):
    with pytest.raises(TypeError):
        call(uuid4())


# ---------- Isolation level (M19) ----------


def test_store_sessions_run_at_read_committed():
    with Session(engine) as session:
        assert session.scalar(text("SHOW transaction_isolation")) == "read committed"


# ---------- The first job marks the run running ----------


def queued_run(case_id: UUID, kind: str = "review") -> UUID:
    with Session(engine) as session:
        run = AgentRunRow(
            case_id=case_id,
            kind=kind,
            status="queued",
            trace_id=uuid4().hex,
            step_budget=REVIEW_MOST_STEPS,
        )
        session.add(run)
        session.commit()
        return run.id


def test_mark_review_running_gives_a_queued_review_a_lease():
    run_id = queued_run(new_case())
    token = mark_review_running(run_id, LEASE_SECONDS)
    assert isinstance(token, UUID)
    with Session(engine) as session:
        row = session.execute(
            text(
                "SELECT status, lease_token, started_at IS NOT NULL AS started, "
                "extract(epoch FROM lease_until - now()) AS left FROM agent_runs WHERE id = :id"
            ),
            {"id": run_id},
        ).one()
    assert row.status == "running"
    assert row.lease_token == token
    assert row.started
    assert LEASE_SECONDS - 2 <= float(row.left) <= LEASE_SECONDS + 2


def test_mark_review_running_refuses_a_running_review(run_and_lease):
    run_id, lease = run_and_lease
    assert mark_review_running(run_id, LEASE_SECONDS) is None
    assert load_review_claim(run_id)[3] == lease.token


def test_mark_review_running_refuses_a_single_run():
    run_id = queued_run(new_case(), kind="single")
    assert mark_review_running(run_id, LEASE_SECONDS) is None
    assert load_review_claim(run_id)[0] == "queued"


# ---------- load_review_claim (Minor 3) ----------


def test_load_review_claim_reads_the_row(run_and_lease):
    run_id, lease = run_and_lease
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_runs SET claims = 3, resumes = 1 WHERE id = :id"), {"id": run_id}
        )
    assert load_review_claim(run_id) == ("running", 3, 1, lease.token)


def test_load_review_claim_of_a_deleted_run_is_none(run_and_lease):
    run_id, _lease = run_and_lease
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM agent_runs WHERE id = :id"), {"id": run_id})
    assert load_review_claim(run_id) is None


# ---------- count_resume and steps_spent ----------


def set_claims(run_id: UUID, claims: int, resumes: int = 0) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_runs SET claims = :c, resumes = :r WHERE id = :id"),
            {"c": claims, "r": resumes, "id": run_id},
        )


def test_count_resume_counts_and_ends_the_running_tasks_in_order(run_and_lease):
    run_id, lease = run_and_lease
    set_claims(run_id, 1)
    # Seeded in this order (M15): writer 2, balance sheet 1, writer 1; plus a finished one.
    start_task(run_id, "writer", 1, lease=None)
    start_task(run_id, "writer", 1, lease=None)
    start_task(run_id, "balance_sheet_analyst", 3, lease=None)
    start_task(run_id, "profit_and_loss_analyst", 3, lease=None)
    end_task(run_id, "profit_and_loss_analyst", 1, "completed", lease=None)
    save_review_step(run_id, "balance_sheet_analyst", 1, a_step(), 3, lease=None)

    resumed, ended = count_resume(run_id, 1, LEASE_SECONDS)

    assert resumed == Lease(run_id=run_id, token=lease.token, seconds=LEASE_SECONDS)
    assert ended == [
        ("balance_sheet_analyst", 1, 1, 10, 2),
        ("writer", 1, 0, 0, 0),
        ("writer", 2, 0, 0, 0),
    ]
    assert load_review_claim(run_id) == ("running", 1, 1, lease.token)
    assert task_rows(run_id) == [
        ("balance_sheet_analyst", 1, "stopped", "interrupted", 1),
        ("profit_and_loss_analyst", 1, "completed", "completed", 0),
        ("writer", 1, "stopped", "interrupted", 0),
        ("writer", 2, "stopped", "interrupted", 0),
    ]


def test_count_resume_renews_the_lease(run_and_lease):
    run_id, _lease = run_and_lease
    set_claims(run_id, 1)
    set_lease_until(run_id, -1)
    before = lease_until_of(run_id)
    count_resume(run_id, 1, LEASE_SECONDS)
    assert lease_until_of(run_id) > before


@pytest.mark.parametrize(
    "claims, resumes, status",
    [(2, 0, "running"), (1, 2, "running"), (1, 0, "stopped")],
    ids=["another claim", "resumed twice", "ended"],
)
def test_count_resume_refused_changes_nothing(run_and_lease, claims, resumes, status):
    run_id, _lease = run_and_lease
    start_task(run_id, "writer", 1, lease=None)
    set_claims(run_id, claims, resumes)
    if status == "stopped":
        stop_run(run_id)
    assert count_resume(run_id, 1, LEASE_SECONDS) == (None, [])
    assert load_review_claim(run_id)[1:3] == (claims, resumes)
    assert task_rows(run_id) == [("writer", 1, "running", None, 0)]


def test_steps_spent_adds_every_execution(run_and_lease):
    run_id, _lease = run_and_lease
    start_task(run_id, "cash_flow_analyst", 3, lease=None)
    save_review_step(run_id, "cash_flow_analyst", 1, a_step(1), 3, lease=None)
    save_review_step(run_id, "cash_flow_analyst", 1, a_step(2), 3, lease=None)
    start_task(run_id, "cash_flow_analyst", 3, lease=None)
    save_review_step(run_id, "cash_flow_analyst", 2, a_step(1), 3, lease=None)
    start_task(run_id, "writer", 1, lease=None)
    save_review_step(run_id, "writer", 1, a_step(1), 1, lease=None)
    assert steps_spent(run_id, "cash_flow_analyst") == 3
    assert steps_spent(run_id, "writer") == 1
    assert steps_spent(run_id, "critic") == 0


# ---------- end_review_run with a lease (R10) ----------


def test_end_review_run_with_the_lease_clears_it(run_and_lease):
    run_id, lease = run_and_lease
    assert end_review_run(run_id, "error", None, None, lease=lease) is True
    assert load_review_claim(run_id)[0] == "stopped"
    assert lease_until_of(run_id) is None


def test_end_review_run_with_a_stale_token_changes_nothing(run_and_lease):
    run_id, lease = run_and_lease
    change_token(run_id)
    before = lease_until_of(run_id)
    assert end_review_run(run_id, "error", None, None, lease=lease) is False
    assert load_review_claim(run_id)[0] == "running"
    assert lease_until_of(run_id) == before


# ---------- S4 race: a guarded write and a sweep claim at the same moment ----------

# R11 (a)'s claim UPDATE, as plain SQL (claim_lost_reviews is task 5; Minor 2), limited
# to the test's run.
CLAIM_SQL = (
    "UPDATE agent_runs SET lease_token = gen_random_uuid(), claims = claims + 1, "
    "lease_until = now() + make_interval(secs => 760) "
    "WHERE kind = 'review' AND status = 'running' AND resumes < 2 AND lease_until < now() "
    "AND id = :id RETURNING id"
)


def claim(run_id: UUID) -> int:
    with engine.begin() as connection:
        rows = connection.execute(text(CLAIM_SQL), {"id": run_id}).all()
        return len(rows)


def race_once(case_id: UUID) -> tuple[bool, int, int]:
    run_id, token = leased_run(case_id, seconds_left=-1)
    lease = Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)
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
        results["claimed"] = claim(run_id)

    threads = [threading.Thread(target=write), threading.Thread(target=sweep)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    steps = count_rows(AgentStepRow, run_id)
    # End the run, so the case can take the next round's run.
    stop_run(run_id)
    return results["saved"], results["claimed"], steps


def test_a_write_and_a_claim_at_the_same_moment_exactly_one_wins():
    case_id = new_case()
    outcomes = []
    for _round in range(20):
        saved, claimed, steps = race_once(case_id)
        # Exactly one wins: never both, never neither.
        assert saved != (claimed == 1), (saved, claimed)
        if saved:
            assert steps == 1
        else:
            assert steps == 0
        outcomes.append(saved)
    assert len(outcomes) == 20
