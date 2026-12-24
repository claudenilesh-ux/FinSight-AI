"""The spec 08a migration: review runs, the agent of each step and the agent_tasks table
(R12), and the API models of the Shared contract."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head,
# and empties every table before each test.

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agents.review_agents import AGENT_TASK_STOP_REASONS, REVIEW_AGENTS
from database.connection import engine
from database.tables import AGENT_STOP_REASONS, AgentRunRow, AgentStepRow, AgentTaskRow, CaseRow
from validations.agent import AgentRun, AgentRunDetail, AgentStep, AgentTask

# The revision before this migration (spec 07, agent runs and memos).
PREVIOUS_REVISION = "d4f7a2c9e815"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")

# The status each agent stop reason goes with (Shared contract, "Agent stop reasons").
TASK_STATUS_OF_REASON = {
    "completed": "completed",
    "skipped": "skipped",
    "step_budget": "stopped",
    "no_progress": "stopped",
    "repeated_tool_call": "stopped",
    "timeout": "stopped",
    "token_budget": "stopped",
    "model_unavailable": "stopped",
    "model_output_unusable": "stopped",
    "sent_back": "stopped",
    "critic_rounds": "stopped",
    "interrupted": "stopped",
    "error": "stopped",
    # Spec 11b: the case used its daily token budget (added by its own migration).
    "case_budget": "stopped",
    # A used-up daily model quota (added by its own migration, 2026-12-24).
    "model_quota": "stopped",
}

# The reasons a "stopped" task may have.
STOPPED_TASK_REASONS = []
for task_reason, task_status in TASK_STATUS_OF_REASON.items():
    if task_status == "stopped":
        STOPPED_TASK_REASONS.append(task_reason)


# ---------------------------------------------------------------------------
# Helpers: insert rows with plain SQL, so the test checks the database's own rules.
# ---------------------------------------------------------------------------


def insert_case(connection, company_name: str = "Dubai Star Trading LLC") -> object:
    case_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO credit_cases (id, company_name, requested_amount, currency, status) "
            "VALUES (:id, :name, 1000, 'AED', 'draft')"
        ),
        {"id": case_id, "name": company_name},
    )
    return case_id


def insert_run(
    connection,
    case_id,
    kind: str = "review",
    status: str = "queued",
    stop_reason=None,
    stopped_agent=None,
) -> object:
    run_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO agent_runs (id, case_id, kind, status, stop_reason, stopped_agent, "
            "trace_id, step_budget) "
            "VALUES (:id, :case_id, :kind, :status, :reason, :stopped_agent, :trace, 32)"
        ),
        {
            "id": run_id,
            "case_id": case_id,
            "kind": kind,
            "status": status,
            "reason": stop_reason,
            "stopped_agent": stopped_agent,
            "trace": uuid4().hex,
        },
    )
    return run_id


def insert_step(
    connection, run_id, agent: str = "balance_sheet_analyst", execution: int = 1, step_number: int = 1
) -> None:
    connection.execute(
        text(
            "INSERT INTO agent_steps (id, run_id, agent, execution, step_number, tool, "
            "arguments, outcome, progress, summary, tokens_in, tokens_out, attempts, latency_ms) "
            "VALUES (:id, :run_id, :agent, :execution, :step, 'get_ratios', '{}', 'ok', true, "
            "'{}', 10, 5, 1, 20)"
        ),
        {
            "id": uuid4(),
            "run_id": run_id,
            "agent": agent,
            "execution": execution,
            "step": step_number,
        },
    )


def insert_task(
    connection,
    run_id,
    agent: str = "balance_sheet_analyst",
    execution: int = 1,
    status: str = "running",
    stop_reason=None,
    finished: bool = False,
) -> object:
    task_id = uuid4()
    finished_at = None
    if finished:
        finished_at = datetime.now(timezone.utc)
    connection.execute(
        text(
            "INSERT INTO agent_tasks (id, run_id, agent, execution, status, stop_reason, "
            "finished_at) VALUES (:id, :run_id, :agent, :execution, :status, :reason, :finished)"
        ),
        {
            "id": task_id,
            "run_id": run_id,
            "agent": agent,
            "execution": execution,
            "status": status,
            "reason": stop_reason,
            "finished": finished_at,
        },
    )
    return task_id


def insert_memo(connection, run_id, case_id) -> None:
    connection.execute(
        text(
            "INSERT INTO memos (id, case_id, run_id, status, sections) "
            "VALUES (:id, :case_id, :run_id, 'draft', '[]')"
        ),
        {"id": uuid4(), "case_id": case_id, "run_id": run_id},
    )


# A queued review run of a new case, ready for tasks or steps.
def review_run(connection) -> object:
    case_id = insert_case(connection)
    return insert_run(connection, case_id)


def count_rows(connection, table: str) -> int:
    return connection.scalar(text(f"SELECT count(*) FROM {table}"))


# Insert inside its own transaction and return the text of the error that refused it.
def refused_rule(insert) -> str:
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert(connection)
    return str(error.value)


def column_names(table: str) -> list[str]:
    with engine.connect() as connection:
        names = []
        for column in inspect(connection).get_columns(table):
            names.append(column["name"])
        return names


def table_names() -> list[str]:
    with engine.connect() as connection:
        return inspect(connection).get_table_names()


def check_texts(table: str) -> dict[str, str]:
    with engine.connect() as connection:
        found = {}
        for check in inspect(connection).get_check_constraints(table):
            found[check["name"]] = check["sqltext"]
        return found


def unique_columns(table: str, name: str) -> list[str]:
    with engine.connect() as connection:
        for constraint in inspect(connection).get_unique_constraints(table):
            if constraint["name"] == name:
                return constraint["column_names"]
    return []


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


# ---------------------------------------------------------------------------
# Upgrade, downgrade, alembic check
# ---------------------------------------------------------------------------


def test_the_migration_follows_the_agent_runs_migration():
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    found = list(script_folder.glob("*_add_review_runs.py"))
    assert len(found) == 1
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in (
        found[0].read_text()
    )


def test_upgrade_downgrade_upgrade(back_at_head_afterwards):
    assert "agent_tasks" in table_names()
    assert "kind" in column_names("agent_runs")

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    assert "agent_tasks" not in table_names()
    run_columns = column_names("agent_runs")
    assert "kind" not in run_columns
    assert "stopped_agent" not in run_columns
    step_columns = column_names("agent_steps")
    assert "agent" not in step_columns
    assert "execution" not in step_columns
    # Spec 07's rules are back: the unique steps and the thirteen stop reasons.
    assert unique_columns("agent_steps", "uq_agent_steps_run_step") == ["run_id", "step_number"]
    reason_check = check_texts("agent_runs")["ck_agent_runs_stop_reason"]
    assert "'error'" in reason_check
    assert "agent_stopped" not in reason_check
    assert "critic_rounds" not in reason_check

    command.upgrade(ALEMBIC_CONFIG, "head")
    assert "agent_tasks" in table_names()
    assert "kind" in column_names("agent_runs")
    assert unique_columns("agent_steps", "uq_agent_steps_run_step") == [
        "run_id",
        "agent",
        "execution",
        "step_number",
    ]


def test_downgrade_with_a_review_run_keeps_the_single_runs(back_at_head_afterwards):
    with engine.begin() as connection:
        case_id = insert_case(connection)
        # A single run of spec 07 with a step and a memo.
        single_run = insert_run(connection, case_id, "single", "completed", "completed")
        insert_step(connection, single_run, agent="memo_agent")
        insert_memo(connection, single_run, case_id)
        # A review that stopped at an agent, with steps of two agents, tasks and a memo.
        review = insert_run(
            connection, case_id, "review", "stopped", "agent_stopped", "risk_analyst"
        )
        insert_step(connection, review, agent="balance_sheet_analyst", step_number=1)
        insert_step(connection, review, agent="cash_flow_analyst", step_number=1)
        insert_task(connection, review, "balance_sheet_analyst", 1, "completed", "completed", True)
        insert_task(connection, review, "risk_analyst", 1, "stopped", "timeout", True)
        completed_review = insert_run(connection, case_id, "review", "completed", "completed")
        insert_memo(connection, completed_review, case_id)
        # The setup really saved the rows.
        assert count_rows(connection, "agent_runs") == 3
        assert count_rows(connection, "agent_tasks") == 2
        assert count_rows(connection, "memos") == 2

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)

    with engine.connect() as connection:
        run_ids = connection.scalars(text("SELECT id FROM agent_runs")).all()
        assert run_ids == [single_run]
        assert count_rows(connection, "agent_steps") == 1
        assert count_rows(connection, "memos") == 1


def test_existing_spec_07_rows_become_single_runs_of_the_memo_agent(back_at_head_afterwards):
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    run_id = uuid4()
    with engine.begin() as connection:
        case_id = insert_case(connection)
        connection.execute(
            text(
                "INSERT INTO agent_runs (id, case_id, status, stop_reason, trace_id, step_budget) "
                "VALUES (:id, :case_id, 'completed', 'completed', :trace, 6)"
            ),
            {"id": run_id, "case_id": case_id, "trace": uuid4().hex},
        )
        connection.execute(
            text(
                "INSERT INTO agent_steps (id, run_id, step_number, tool, arguments, outcome, "
                "progress, summary, tokens_in, tokens_out, attempts, latency_ms) "
                "VALUES (:id, :run_id, 1, 'get_ratios', '{}', 'ok', true, '{}', 10, 5, 1, 20)"
            ),
            {"id": uuid4(), "run_id": run_id},
        )

    command.upgrade(ALEMBIC_CONFIG, "head")

    with engine.connect() as connection:
        run = connection.execute(
            text("SELECT kind, stopped_agent FROM agent_runs WHERE id = :id"), {"id": run_id}
        ).one()
        step = connection.execute(
            text("SELECT agent, execution FROM agent_steps WHERE run_id = :id"), {"id": run_id}
        ).one()
    assert run.kind == "single"
    assert run.stopped_agent is None
    assert step.agent == "memo_agent"
    assert step.execution == 1


def test_alembic_check_finds_no_difference():
    """The Python tables and the migrations describe the same schema."""
    command.check(ALEMBIC_CONFIG)


def test_the_migration_writes_the_names_by_hand():
    """Frozen names: the migration never imports them, so it never changes later."""
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    source = list(script_folder.glob("*_add_review_runs.py"))[0].read_text()
    assert "import agents" not in source
    assert "from agents" not in source
    assert "from database" not in source
    for name in REVIEW_AGENTS:
        assert f"'{name}'" in source
    # "case_budget" came later, with its own migration (spec 11b).
    # "model_quota" too (2026-12-24).
    later = ["case_budget", "model_quota"]
    for reason in AGENT_TASK_STOP_REASONS:
        if reason not in later:
            assert f"'{reason}'" in source
    for reason in AGENT_STOP_REASONS:
        if reason not in later:
            assert f"'{reason}'" in source


# ---------------------------------------------------------------------------
# agent_runs: kind, stopped_agent and the two new stop reasons
# ---------------------------------------------------------------------------


def test_the_stop_reasons_end_with_the_two_of_the_review():
    # Then the case budget of spec 11b and the daily model quota (2026-12-24).
    assert len(AGENT_STOP_REASONS) == 17
    assert list(AGENT_STOP_REASONS[-4:]) == [
        "agent_stopped", "critic_rounds", "case_budget", "model_quota",
    ]  # fmt: skip


@pytest.mark.parametrize("kind", ["single", "review"])
def test_a_run_accepts_each_kind(kind):
    with engine.begin() as connection:
        insert_run(connection, insert_case(connection), kind)
        assert count_rows(connection, "agent_runs") == 1


@pytest.mark.parametrize("bad_kind", ["multi", "Review", ""])
def test_an_unknown_kind_is_refused(bad_kind):
    def insert(connection):
        insert_run(connection, insert_case(connection), bad_kind)

    assert "ck_agent_runs_kind" in refused_rule(insert)


def test_a_run_saved_without_a_kind_is_single():
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = uuid4()
        connection.execute(
            text(
                "INSERT INTO agent_runs (id, case_id, status, trace_id, step_budget) "
                "VALUES (:id, :case_id, 'queued', :trace, 6)"
            ),
            {"id": run_id, "case_id": case_id, "trace": uuid4().hex},
        )
        kind = connection.scalar(text("SELECT kind FROM agent_runs WHERE id = :id"), {"id": run_id})
    assert kind == "single"


@pytest.mark.parametrize("agent", REVIEW_AGENTS)
def test_a_run_stopped_at_each_review_agent_is_saved(agent):
    with engine.begin() as connection:
        insert_run(connection, insert_case(connection), "review", "stopped", "agent_stopped", agent)
        assert count_rows(connection, "agent_runs") == 1


@pytest.mark.parametrize("bad_agent", ["memo_agent", "supervisor", "Writer", ""])
def test_a_stopped_agent_that_is_not_a_review_agent_is_refused(bad_agent):
    def insert(connection):
        insert_run(
            connection, insert_case(connection), "review", "stopped", "agent_stopped", bad_agent
        )

    assert "ck_agent_runs_stopped_agent" in refused_rule(insert)


def test_agent_stopped_without_a_stopped_agent_is_refused():
    def insert(connection):
        insert_run(connection, insert_case(connection), "review", "stopped", "agent_stopped", None)

    assert "ck_agent_runs_stopped_agent_reason" in refused_rule(insert)


@pytest.mark.parametrize(
    "status, reason",
    [("stopped", "timeout"), ("stopped", "critic_rounds"), ("completed", "completed")],
)
def test_a_stopped_agent_with_another_reason_is_refused(status, reason):
    def insert(connection):
        insert_run(connection, insert_case(connection), "review", status, reason, "writer")

    assert "ck_agent_runs_stopped_agent_reason" in refused_rule(insert)


@pytest.mark.parametrize("status", ["queued", "running"])
def test_an_active_run_with_a_stopped_agent_is_refused(status):
    def insert(connection):
        insert_run(connection, insert_case(connection), "review", status, None, "writer")

    assert "ck_agent_runs_stopped_agent_reason" in refused_rule(insert)


def test_critic_rounds_is_a_stop_reason_without_a_stopped_agent():
    with engine.begin() as connection:
        insert_run(connection, insert_case(connection), "review", "stopped", "critic_rounds")
        assert count_rows(connection, "agent_runs") == 1


def test_a_stopped_agent_longer_than_forty_characters_is_refused():
    with pytest.raises(Exception) as error:
        with engine.begin() as connection:
            insert_run(
                connection, insert_case(connection), "review", "stopped", "agent_stopped", "x" * 41
            )
    assert "character varying(40)" in str(error.value)


# ---------------------------------------------------------------------------
# agent_steps: agent and execution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("agent", ["memo_agent"] + REVIEW_AGENTS)
def test_a_step_accepts_each_agent(agent):
    with engine.begin() as connection:
        insert_step(connection, review_run(connection), agent=agent)
        assert count_rows(connection, "agent_steps") == 1


@pytest.mark.parametrize("bad_agent", ["supervisor", "Critic", ""])
def test_a_step_of_an_unknown_agent_is_refused(bad_agent):
    def insert(connection):
        insert_step(connection, review_run(connection), agent=bad_agent)

    assert "ck_agent_steps_agent" in refused_rule(insert)


@pytest.mark.parametrize("execution", [0, -1])
def test_a_step_execution_below_one_is_refused(execution):
    def insert(connection):
        insert_step(connection, review_run(connection), execution=execution)

    assert "ck_agent_steps_execution" in refused_rule(insert)


def test_the_same_step_number_for_two_agents_of_one_run_is_allowed():
    with engine.begin() as connection:
        run_id = review_run(connection)
        insert_step(connection, run_id, agent="balance_sheet_analyst", step_number=1)
        insert_step(connection, run_id, agent="cash_flow_analyst", step_number=1)
        assert count_rows(connection, "agent_steps") == 2


def test_the_same_step_number_in_two_executions_of_one_agent_is_allowed():
    with engine.begin() as connection:
        run_id = review_run(connection)
        insert_step(connection, run_id, agent="writer", execution=1, step_number=1)
        insert_step(connection, run_id, agent="writer", execution=2, step_number=1)
        assert count_rows(connection, "agent_steps") == 2


def test_the_same_step_number_twice_for_one_agent_and_execution_is_refused():
    def insert(connection):
        run_id = review_run(connection)
        insert_step(connection, run_id, agent="writer", execution=2, step_number=1)
        insert_step(connection, run_id, agent="writer", execution=2, step_number=1)

    assert "uq_agent_steps_run_step" in refused_rule(insert)


def test_a_step_saved_without_agent_and_execution_is_the_memo_agents_first():
    with engine.begin() as connection:
        run_id = review_run(connection)
        connection.execute(
            text(
                "INSERT INTO agent_steps (id, run_id, step_number, tool, arguments, outcome, "
                "progress, summary, tokens_in, tokens_out, attempts, latency_ms) "
                "VALUES (:id, :run_id, 1, 'get_ratios', '{}', 'ok', true, '{}', 10, 5, 1, 20)"
            ),
            {"id": uuid4(), "run_id": run_id},
        )
        step = connection.execute(text("SELECT agent, execution FROM agent_steps")).one()
    assert step.agent == "memo_agent"
    assert step.execution == 1


# ---------------------------------------------------------------------------
# agent_tasks
# ---------------------------------------------------------------------------


def test_a_running_task_is_saved_with_its_defaults():
    with engine.begin() as connection:
        task_id = insert_task(connection, review_run(connection))
        row = connection.execute(
            text(
                "SELECT steps_used, step_budget, tokens_in, tokens_out, model, prompt_version, "
                "started_at, finished_at FROM agent_tasks WHERE id = :id"
            ),
            {"id": task_id},
        ).one()
    assert row.steps_used == 0
    assert row.step_budget == 0
    assert row.tokens_in == 0
    assert row.tokens_out == 0
    assert row.model is None
    assert row.prompt_version is None
    assert row.started_at is not None
    assert row.finished_at is None


def test_the_task_reasons_are_the_thirteen_of_the_shared_contract():
    assert list(AGENT_TASK_STOP_REASONS) == list(TASK_STATUS_OF_REASON)


@pytest.mark.parametrize("reason, status", list(TASK_STATUS_OF_REASON.items()))
def test_an_ended_task_accepts_each_reason_with_its_status(reason, status):
    with engine.begin() as connection:
        insert_task(connection, review_run(connection), "writer", 1, status, reason, True)
        assert count_rows(connection, "agent_tasks") == 1


@pytest.mark.parametrize("agent", REVIEW_AGENTS)
def test_a_task_accepts_each_review_agent(agent):
    with engine.begin() as connection:
        insert_task(connection, review_run(connection), agent)
        assert count_rows(connection, "agent_tasks") == 1


@pytest.mark.parametrize("bad_agent", ["memo_agent", "supervisor", ""])
def test_a_task_of_an_agent_outside_the_review_is_refused(bad_agent):
    def insert(connection):
        insert_task(connection, review_run(connection), bad_agent)

    assert "ck_agent_tasks_agent" in refused_rule(insert)


@pytest.mark.parametrize("execution", [0, -1])
def test_a_task_execution_below_one_is_refused(execution):
    def insert(connection):
        insert_task(connection, review_run(connection), execution=execution)

    assert "ck_agent_tasks_execution" in refused_rule(insert)


def test_the_same_execution_of_one_agent_twice_is_refused():
    def insert(connection):
        run_id = review_run(connection)
        insert_task(connection, run_id, "writer", 1, "stopped", "sent_back", True)
        insert_task(connection, run_id, "writer", 1)

    assert "uq_agent_tasks_run_agent_execution" in refused_rule(insert)


def test_two_executions_of_one_agent_and_one_of_another_are_allowed():
    with engine.begin() as connection:
        run_id = review_run(connection)
        insert_task(connection, run_id, "writer", 1, "stopped", "sent_back", True)
        insert_task(connection, run_id, "writer", 2)
        insert_task(connection, run_id, "critic", 1)
        assert count_rows(connection, "agent_tasks") == 3


@pytest.mark.parametrize("bad_status", ["queued", "failed", "Completed", ""])
def test_a_task_with_an_unknown_status_is_refused(bad_status):
    def insert(connection):
        insert_task(connection, review_run(connection), status=bad_status, stop_reason="error", finished=True)

    assert "ck_agent_tasks_status" in refused_rule(insert)


@pytest.mark.parametrize("bad_reason", ["agent_stopped", "no_ratio_value", "Timeout"])
def test_a_task_with_an_unknown_reason_is_refused(bad_reason):
    def insert(connection):
        insert_task(connection, review_run(connection), status="stopped", stop_reason=bad_reason, finished=True)

    assert "ck_agent_tasks_stop_reason" in refused_rule(insert)


def test_a_running_task_with_a_reason_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="running", stop_reason="timeout")

    assert "ck_agent_tasks_reason_when_running" in refused_rule(insert)


def test_a_stopped_task_without_a_reason_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="stopped", finished=True)

    assert "ck_agent_tasks_reason_when_running" in refused_rule(insert)


def test_a_running_task_with_an_end_time_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="running", finished=True)

    assert "ck_agent_tasks_finished_when_running" in refused_rule(insert)


def test_a_stopped_task_without_an_end_time_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="stopped", stop_reason="timeout")

    assert "ck_agent_tasks_finished_when_running" in refused_rule(insert)


@pytest.mark.parametrize("reason", STOPPED_TASK_REASONS)
def test_a_completed_task_with_another_reason_is_refused(reason):
    def insert(connection):
        insert_task(connection, review_run(connection), status="completed", stop_reason=reason, finished=True)

    assert "ck_agent_tasks_completed_reason" in refused_rule(insert)


def test_a_stopped_task_with_the_reason_completed_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="stopped", stop_reason="completed", finished=True)

    assert "ck_agent_tasks_completed_reason" in refused_rule(insert)


@pytest.mark.parametrize("reason", STOPPED_TASK_REASONS)
def test_a_skipped_task_with_another_reason_is_refused(reason):
    def insert(connection):
        insert_task(connection, review_run(connection), status="skipped", stop_reason=reason, finished=True)

    assert "ck_agent_tasks_skipped_reason" in refused_rule(insert)


def test_a_stopped_task_with_the_reason_skipped_is_refused():
    def insert(connection):
        insert_task(connection, review_run(connection), status="stopped", stop_reason="skipped", finished=True)

    assert "ck_agent_tasks_skipped_reason" in refused_rule(insert)


def test_a_task_of_an_unknown_run_is_refused():
    def insert(connection):
        insert_task(connection, uuid4())

    assert "agent_tasks_run_id_fkey" in refused_rule(insert)


# ---------------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------------


def test_deleting_a_case_deletes_its_runs_tasks_and_steps():
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = insert_run(connection, case_id)
        insert_task(connection, run_id, "balance_sheet_analyst")
        insert_task(connection, run_id, "cash_flow_analyst")
        insert_step(connection, run_id)
        # Another case's rows must stay.
        other_run = insert_run(connection, insert_case(connection, "Gulf Crescent Foods LLC"))
        insert_task(connection, other_run, "writer")
        insert_step(connection, other_run, agent="writer")

        # The setup really saved the rows, so the counts after the delete mean something.
        assert count_rows(connection, "agent_tasks") == 3
        assert count_rows(connection, "agent_steps") == 2

        connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": case_id})

        assert count_rows(connection, "agent_runs") == 1
        assert count_rows(connection, "agent_tasks") == 1
        assert count_rows(connection, "agent_steps") == 1


# ---------------------------------------------------------------------------
# The Python tables match the migration
# ---------------------------------------------------------------------------


def test_a_review_run_with_a_task_through_the_python_model():
    with Session(engine) as session:
        case = CaseRow(company_name="Dubai Star Trading LLC", requested_amount=1000, currency="AED")
        session.add(case)
        session.flush()
        run = AgentRunRow(case_id=case.id, kind="review", trace_id=uuid4().hex, step_budget=32)
        session.add(run)
        session.flush()
        task = AgentTaskRow(run_id=run.id, agent="cash_flow_analyst", execution=1, status="running")
        session.add(task)
        session.add(
            AgentStepRow(
                run_id=run.id,
                agent="cash_flow_analyst",
                execution=1,
                step_number=1,
                tool="get_ratios",
                arguments={},
                outcome="ok",
                progress=True,
                summary={},
                tokens_in=10,
                tokens_out=5,
                attempts=1,
                latency_ms=20,
            )
        )
        session.commit()
        session.refresh(run)
        session.refresh(task)

        assert run.kind == "review"
        assert run.stopped_agent is None
        assert run.steps[0].agent == "cash_flow_analyst"
        assert run.steps[0].execution == 1
        assert task.status == "running"
        assert task.stop_reason is None
        assert task.steps_used == 0
        assert task.step_budget == 0
        assert task.tokens_in == 0
        assert task.tokens_out == 0
        assert task.model is None
        assert task.prompt_version is None
        assert task.started_at is not None
        assert task.finished_at is None


def test_a_new_run_and_step_through_the_python_model_are_the_memo_agents():
    with Session(engine) as session:
        case = CaseRow(company_name="Dubai Star Trading LLC", requested_amount=1000, currency="AED")
        session.add(case)
        session.flush()
        run = AgentRunRow(case_id=case.id, trace_id=uuid4().hex, step_budget=6)
        session.add(run)
        session.flush()
        step = AgentStepRow(
            run_id=run.id,
            step_number=1,
            tool=None,
            arguments=None,
            outcome="model_error",
            progress=False,
            summary={},
            tokens_in=0,
            tokens_out=0,
            attempts=3,
            latency_ms=5,
        )
        session.add(step)
        session.commit()
        session.refresh(run)
        session.refresh(step)
        assert run.kind == "single"
        assert step.agent == "memo_agent"
        assert step.execution == 1


# ---------------------------------------------------------------------------
# API models (Shared contract)
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

RUN_FIELDS = {
    "id": str(uuid4()),
    "case_id": str(uuid4()),
    "kind": "review",
    "status": "stopped",
    "stop_reason": "agent_stopped",
    "stop_message": "An agent of the review stopped before it finished.",
    "stopped_agent": "risk_analyst",
    "trace_id": "a" * 32,
    "model": "mock",
    "prompt_version": None,
    "steps_used": 9,
    "step_budget": 32,
    "most_steps": 32,
    "tokens_in": 1000,
    "tokens_out": 200,
    "token_budget": 69000,
    "created_at": NOW,
    "started_at": NOW,
    "finished_at": NOW,
    "memo_id": None,
    "resumes": 0,
}

STEP_FIELDS = {
    "agent": "cash_flow_analyst",
    "agent_label": "Cash flow analyst",
    "execution": 1,
    "step_number": 1,
    "tool": "get_ratios",
    "arguments": {},
    "outcome": "ok",
    "progress": True,
    "summary": {"ratios_with_value": 2},
    "tokens_in": 10,
    "tokens_out": 5,
    "attempts": 1,
    "latency_ms": 20,
    "created_at": NOW,
}

TASK_FIELDS = {
    "agent": "writer",
    "label": "Writer",
    "execution": 2,
    "status": "stopped",
    "stop_reason": "sent_back",
    "stop_message": "The critic found problems and sent the draft back to the writer.",
    "steps_used": 1,
    "step_budget": 1,
    "tokens_in": 3000,
    "tokens_out": 400,
    "model": "mock",
    "prompt_version": "memo_writer v1",
    "started_at": NOW,
    "finished_at": NOW,
}


def test_a_review_run_detail_carries_its_agents_and_steps():
    detail = AgentRunDetail(**RUN_FIELDS, steps=[STEP_FIELDS], agents=[TASK_FIELDS])
    sent = detail.model_dump(mode="json")
    assert sent["kind"] == "review"
    assert sent["stopped_agent"] == "risk_analyst"
    assert sent["most_steps"] == 32
    assert sent["token_budget"] == 69000
    assert sent["steps"][0]["agent"] == "cash_flow_analyst"
    assert sent["steps"][0]["agent_label"] == "Cash flow analyst"
    assert sent["steps"][0]["execution"] == 1
    assert sent["agents"][0]["label"] == "Writer"
    assert sent["agents"][0]["prompt_version"] == "memo_writer v1"
    assert sent["agents"][0]["status"] == "stopped"


def test_the_models_have_exactly_the_fields_of_the_shared_contract():
    run_fields = set(AgentRun.model_fields)
    assert run_fields == set(RUN_FIELDS)
    assert set(AgentRunDetail.model_fields) == run_fields | {"steps", "agents"}
    assert set(AgentStep.model_fields) == set(STEP_FIELDS)
    assert set(AgentTask.model_fields) == set(TASK_FIELDS)


@pytest.mark.parametrize(
    "field", ["kind", "stopped_agent", "most_steps", "token_budget", "resumes"]
)
def test_a_run_needs_each_new_field(field):
    """No defaults: the route sets them from the run's kind."""
    fields = dict(RUN_FIELDS)
    del fields[field]
    with pytest.raises(ValidationError):
        AgentRun(**fields)


def test_a_run_of_an_unknown_kind_is_refused():
    fields = dict(RUN_FIELDS)
    fields["kind"] = "multi"
    with pytest.raises(ValidationError):
        AgentRun(**fields)


@pytest.mark.parametrize("field", ["agent", "agent_label", "execution"])
def test_a_step_needs_each_new_field(field):
    fields = dict(STEP_FIELDS)
    del fields[field]
    with pytest.raises(ValidationError):
        AgentStep(**fields)


@pytest.mark.parametrize("status", ["running", "completed", "stopped", "skipped"])
def test_a_task_accepts_each_status(status):
    fields = dict(TASK_FIELDS)
    fields["status"] = status
    assert AgentTask(**fields).status == status


@pytest.mark.parametrize("bad_status", ["queued", "failed", ""])
def test_a_task_with_an_unknown_status_is_refused_by_the_model(bad_status):
    fields = dict(TASK_FIELDS)
    fields["status"] = bad_status
    with pytest.raises(ValidationError):
        AgentTask(**fields)


def test_a_running_task_may_have_no_reason_model_or_end_time():
    fields = dict(TASK_FIELDS)
    fields.update(
        {
            "status": "running",
            "stop_reason": None,
            "stop_message": None,
            "model": None,
            "prompt_version": None,
            "finished_at": None,
        }
    )
    task = AgentTask(**fields)
    assert task.finished_at is None
    assert task.model is None
