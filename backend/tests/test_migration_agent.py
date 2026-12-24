"""The spec 07 migration: agent runs, their steps, memos and memo approvals (R12),
and the API models of the Shared contract."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head,
# and empties every table before each test.

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database.connection import engine
from database.tables import (
    AGENT_STOP_REASONS,
    AgentRunRow,
    AgentStepRow,
    CaseRow,
    MemoApprovalRow,
    MemoRow,
)
from validations.agent import (
    MOST_STEPS_SHOWN,
    TOKEN_BUDGET_SHOWN,
    AgentRun,
    AgentRunDetail,
)
from validations.memos import (
    CaseCitationIn,
    DocumentCitationIn,
    MemoDecision,
    MemoEdit,
    RatioCitationIn,
)

# The revision before this migration (spec 05, chunks and search index).
PREVIOUS_REVISION = "c5e8f1a3d702"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")

NEW_TABLES = ["agent_runs", "agent_steps", "memos", "memo_approvals"]

# The thirteen reasons of spec 07's R4, then the two of spec 08a (R30), in the specs' order.
SPEC_STOP_REASONS = [
    "completed",
    "finished_incomplete",
    "no_ratio_value",
    "step_budget",
    "no_progress",
    "repeated_tool_call",
    "timeout",
    "token_budget",
    "model_unavailable",
    "model_output_unusable",
    "queue_unavailable",
    "interrupted",
    "error",
    "agent_stopped",
    "critic_rounds",
]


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
    connection, case_id, status: str = "queued", stop_reason=None, stopped_agent=None
) -> object:
    run_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO agent_runs (id, case_id, status, stop_reason, stopped_agent, "
            "trace_id, step_budget) "
            "VALUES (:id, :case_id, :status, :reason, :stopped_agent, :trace, 6)"
        ),
        {
            "id": run_id,
            "case_id": case_id,
            "status": status,
            "reason": stop_reason,
            "stopped_agent": stopped_agent,
            "trace": uuid4().hex,
        },
    )
    return run_id


def insert_step(connection, run_id, step_number: int = 1, outcome: str = "ok") -> None:
    connection.execute(
        text(
            "INSERT INTO agent_steps (id, run_id, step_number, tool, arguments, outcome, "
            "progress, summary, tokens_in, tokens_out, attempts, latency_ms) "
            "VALUES (:id, :run_id, :step, 'get_ratios', '{}', :outcome, true, "
            "'{\"ratios_with_value\": 6}', 10, 5, 1, 20)"
        ),
        {"id": uuid4(), "run_id": run_id, "step": step_number, "outcome": outcome},
    )


def insert_memo(
    connection,
    run_id,
    case_id,
    status: str = "draft",
    version: int = 1,
    approved_sections: str | None = None,
) -> object:
    memo_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO memos (id, case_id, run_id, status, version, sections, "
            "approved_sections) "
            "VALUES (:id, :case_id, :run_id, :status, :version, '[]', "
            "CAST(:approved AS jsonb))"
        ),
        {
            "id": memo_id,
            "case_id": case_id,
            "run_id": run_id,
            "status": status,
            "version": version,
            "approved": approved_sections,
        },
    )
    return memo_id


def insert_approval(connection, memo_id, action: str = "edited") -> None:
    connection.execute(
        text(
            "INSERT INTO memo_approvals (id, memo_id, action, reviewer, memo_version, "
            "sections_before) VALUES (:id, :memo_id, :action, 'Layla', 1, '[]')"
        ),
        {"id": uuid4(), "memo_id": memo_id, "action": action},
    )


# A case with one completed run, so memos can be added to it.
def completed_run(connection) -> tuple[object, object]:
    case_id = insert_case(connection)
    run_id = insert_run(connection, case_id, "completed", "completed")
    return case_id, run_id


def count_rows(connection, table: str) -> int:
    return connection.scalar(text(f"SELECT count(*) FROM {table}"))


# Insert inside its own transaction and return the name of the rule that refused it.
def refused_rule(insert) -> str:
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            insert(connection)
    return str(error.value)


# ---------------------------------------------------------------------------
# Upgrade, downgrade, alembic check
# ---------------------------------------------------------------------------


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def table_names() -> list[str]:
    with engine.connect() as connection:
        return inspect(connection).get_table_names()


def test_upgrade_downgrade_upgrade(back_at_head_afterwards):
    for name in NEW_TABLES:
        assert name in table_names()

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    names = table_names()
    for name in NEW_TABLES:
        assert name not in names
    # The older tables are kept.
    assert "chunks" in names
    assert "credit_cases" in names

    command.upgrade(ALEMBIC_CONFIG, "head")
    for name in NEW_TABLES:
        assert name in table_names()


def test_alembic_check_finds_no_difference():
    """The Python tables and the migrations describe the same schema."""
    # command.check raises when autogenerate would write a new migration.
    command.check(ALEMBIC_CONFIG)


def test_the_migration_follows_the_chunks_migration():
    script_folder = Path(__file__).parents[1] / "migrations" / "versions"
    found = list(script_folder.glob("*_add_agent_runs_and_memos.py"))
    assert len(found) == 1
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in (
        found[0].read_text()
    )


# ---------------------------------------------------------------------------
# agent_runs
# ---------------------------------------------------------------------------


def test_the_stop_reasons_are_the_fifteen_of_the_spec():
    # The sixteenth, "case_budget", came later with its own migration (spec 11b), and
    # the seventeenth, "model_quota", with another (Gemini's daily quota, 2026-12-24).
    assert list(AGENT_STOP_REASONS) == SPEC_STOP_REASONS + ["case_budget", "model_quota"]


@pytest.mark.parametrize("status", ["queued", "running"])
def test_an_active_run_without_a_reason_is_saved(status):
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = insert_run(connection, case_id, status)
        row = connection.execute(
            text(
                "SELECT steps_used, tokens_in, tokens_out, created_at, status_changed_at, "
                "started_at, finished_at, model, prompt_version FROM agent_runs WHERE id = :id"
            ),
            {"id": run_id},
        ).one()
    assert row.steps_used == 0
    assert row.tokens_in == 0
    assert row.tokens_out == 0
    assert row.created_at is not None
    assert row.status_changed_at is not None
    assert row.started_at is None
    assert row.finished_at is None
    assert row.model is None
    assert row.prompt_version is None


@pytest.mark.parametrize("reason", SPEC_STOP_REASONS[1:])
def test_a_stopped_run_accepts_each_reason_but_completed(reason):
    # A review stopped at an agent must name the agent (spec 08a, R12).
    stopped_agent = None
    if reason == "agent_stopped":
        stopped_agent = "risk_analyst"
    with engine.begin() as connection:
        case_id = insert_case(connection)
        insert_run(connection, case_id, "stopped", reason, stopped_agent)
        assert count_rows(connection, "agent_runs") == 1


def test_a_completed_run_with_the_reason_completed_is_saved():
    with engine.begin() as connection:
        completed_run(connection)
        assert count_rows(connection, "agent_runs") == 1


@pytest.mark.parametrize("bad_status", ["done", "COMPLETED", "", "failed"])
def test_an_unknown_status_is_refused(bad_status):
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, bad_status)

    assert "ck_agent_runs_status" in refused_rule(insert)


@pytest.mark.parametrize("bad_reason", ["crashed", "Completed", "timeout "])
def test_an_unknown_reason_is_refused(bad_reason):
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, "stopped", bad_reason)

    assert "ck_agent_runs_stop_reason" in refused_rule(insert)


def test_a_stopped_run_without_a_reason_is_refused():
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, "stopped", None)

    assert "ck_agent_runs_reason_when_ended" in refused_rule(insert)


def test_a_completed_run_without_a_reason_is_refused():
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, "completed", None)

    # Both rules refuse this row; PostgreSQL names whichever it checks first.
    # The tests above and below each have a row that only one of them refuses.
    rule = refused_rule(insert)
    assert "ck_agent_runs_reason_when_ended" in rule or "ck_agent_runs_completed_reason" in rule


@pytest.mark.parametrize("status", ["queued", "running"])
def test_an_active_run_with_a_reason_is_refused(status):
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, status, "timeout")

    assert "ck_agent_runs_reason_when_ended" in refused_rule(insert)


def test_a_completed_run_with_another_reason_is_refused():
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, "completed", "timeout")

    assert "ck_agent_runs_completed_reason" in refused_rule(insert)


def test_a_stopped_run_with_the_reason_completed_is_refused():
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, "stopped", "completed")

    assert "ck_agent_runs_completed_reason" in refused_rule(insert)


@pytest.mark.parametrize(
    "first, second",
    [("queued", "queued"), ("queued", "running"), ("running", "running")],
)
def test_two_active_runs_of_one_case_are_refused(first, second):
    def insert(connection):
        case_id = insert_case(connection)
        insert_run(connection, case_id, first)
        insert_run(connection, case_id, second)

    assert "uq_agent_runs_one_active" in refused_rule(insert)


def test_one_active_and_ended_runs_of_one_case_are_allowed():
    with engine.begin() as connection:
        case_id = insert_case(connection)
        insert_run(connection, case_id, "stopped", "timeout")
        insert_run(connection, case_id, "completed", "completed")
        insert_run(connection, case_id, "running")
        assert count_rows(connection, "agent_runs") == 3


def test_active_runs_of_two_cases_are_allowed():
    with engine.begin() as connection:
        insert_run(connection, insert_case(connection, "Case A LLC"), "running")
        insert_run(connection, insert_case(connection, "Case B LLC"), "running")
        assert count_rows(connection, "agent_runs") == 2


def test_a_run_of_an_unknown_case_is_refused():
    def insert(connection):
        insert_run(connection, uuid4())

    assert "agent_runs_case_id_fkey" in refused_rule(insert)


# ---------------------------------------------------------------------------
# agent_steps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcome", ["ok", "tool_error", "refused", "repeated", "stopped", "model_error"]
)
def test_a_step_accepts_each_outcome(outcome):
    with engine.begin() as connection:
        run_id = insert_run(connection, insert_case(connection))
        insert_step(connection, run_id, outcome=outcome)
        assert count_rows(connection, "agent_steps") == 1


@pytest.mark.parametrize("bad_outcome", ["error", "OK", ""])
def test_a_step_with_an_unknown_outcome_is_refused(bad_outcome):
    def insert(connection):
        run_id = insert_run(connection, insert_case(connection))
        insert_step(connection, run_id, outcome=bad_outcome)

    assert "ck_agent_steps_outcome" in refused_rule(insert)


@pytest.mark.parametrize("step_number", [0, -1])
def test_a_step_number_below_one_is_refused(step_number):
    def insert(connection):
        run_id = insert_run(connection, insert_case(connection))
        insert_step(connection, run_id, step_number=step_number)

    assert "ck_agent_steps_step_number" in refused_rule(insert)


def test_the_same_step_number_twice_in_one_run_is_refused():
    def insert(connection):
        run_id = insert_run(connection, insert_case(connection))
        insert_step(connection, run_id, step_number=2)
        insert_step(connection, run_id, step_number=2)

    assert "uq_agent_steps_run_step" in refused_rule(insert)


def test_a_model_error_step_has_no_tool_and_no_arguments():
    with engine.begin() as connection:
        run_id = insert_run(connection, insert_case(connection))
        connection.execute(
            text(
                "INSERT INTO agent_steps (id, run_id, step_number, tool, arguments, outcome, "
                "progress, summary, tokens_in, tokens_out, attempts, latency_ms) "
                "VALUES (:id, :run_id, 1, NULL, NULL, 'model_error', false, "
                "'{\"error\": \"model_unavailable\"}', 0, 0, 3, 100)"
            ),
            {"id": uuid4(), "run_id": run_id},
        )
        created_at = connection.scalar(text("SELECT created_at FROM agent_steps"))
    assert created_at is not None


# ---------------------------------------------------------------------------
# memos and memo_approvals
# ---------------------------------------------------------------------------


def test_a_draft_memo_is_saved_with_its_defaults():
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        memo_id = uuid4()
        connection.execute(
            text(
                "INSERT INTO memos (id, case_id, run_id, status, sections) "
                "VALUES (:id, :case_id, :run_id, 'draft', '[]')"
            ),
            {"id": memo_id, "case_id": case_id, "run_id": run_id},
        )
        row = connection.execute(
            text(
                "SELECT version, approved_sections, created_at, updated_at, decided_at "
                "FROM memos WHERE id = :id"
            ),
            {"id": memo_id},
        ).one()
    assert row.version == 1
    assert row.approved_sections is None
    assert row.created_at is not None
    assert row.updated_at is not None
    assert row.decided_at is None


def test_an_approved_memo_with_its_frozen_text_is_saved():
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        insert_memo(
            connection, run_id, case_id, "approved", 2, '{"sections": [], "citations": []}'
        )
        assert count_rows(connection, "memos") == 1


@pytest.mark.parametrize("bad_status", ["final", "Draft", ""])
def test_a_memo_with_an_unknown_status_is_refused(bad_status):
    def insert(connection):
        case_id, run_id = completed_run(connection)
        insert_memo(connection, run_id, case_id, bad_status)

    assert "ck_memos_status" in refused_rule(insert)


def test_a_memo_version_below_one_is_refused():
    def insert(connection):
        case_id, run_id = completed_run(connection)
        insert_memo(connection, run_id, case_id, version=0)

    assert "ck_memos_version" in refused_rule(insert)


def test_an_approved_memo_without_frozen_text_is_refused():
    def insert(connection):
        case_id, run_id = completed_run(connection)
        insert_memo(connection, run_id, case_id, "approved", approved_sections=None)

    assert "ck_memos_approved_sections" in refused_rule(insert)


@pytest.mark.parametrize("status", ["draft", "rejected"])
def test_a_memo_that_is_not_approved_with_frozen_text_is_refused(status):
    def insert(connection):
        case_id, run_id = completed_run(connection)
        insert_memo(connection, run_id, case_id, status, approved_sections='{"sections": []}')

    assert "ck_memos_approved_sections" in refused_rule(insert)


def test_a_memo_naming_another_cases_run_is_refused():
    """Hard rule 5: the composite foreign key ties a memo to its run's case."""

    def insert(connection):
        _, run_of_a = completed_run(connection)
        case_b = insert_case(connection, "Gulf Crescent Foods LLC")
        insert_memo(connection, run_of_a, case_b)

    assert "fk_memos_run_case" in refused_rule(insert)


def test_two_memos_of_one_run_are_refused():
    def insert(connection):
        case_id, run_id = completed_run(connection)
        insert_memo(connection, run_id, case_id)
        insert_memo(connection, run_id, case_id)

    assert "uq_memos_run" in refused_rule(insert)


@pytest.mark.parametrize("action", ["edited", "approved", "rejected"])
def test_an_approval_row_accepts_each_action(action):
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        memo_id = insert_memo(connection, run_id, case_id)
        insert_approval(connection, memo_id, action)
        assert count_rows(connection, "memo_approvals") == 1


@pytest.mark.parametrize("bad_action", ["created", "Approved", ""])
def test_an_approval_row_with_an_unknown_action_is_refused(bad_action):
    def insert(connection):
        case_id, run_id = completed_run(connection)
        memo_id = insert_memo(connection, run_id, case_id)
        insert_approval(connection, memo_id, bad_action)

    assert "ck_memo_approvals_action" in refused_rule(insert)


def test_a_reviewer_name_longer_than_one_hundred_characters_is_refused():
    with pytest.raises(Exception) as error:
        with engine.begin() as connection:
            case_id, run_id = completed_run(connection)
            memo_id = insert_memo(connection, run_id, case_id)
            connection.execute(
                text(
                    "INSERT INTO memo_approvals (id, memo_id, action, reviewer, memo_version) "
                    "VALUES (:id, :memo_id, 'approved', :reviewer, 1)"
                ),
                {"id": uuid4(), "memo_id": memo_id, "reviewer": "x" * 101},
            )
    assert "character varying(100)" in str(error.value)


# ---------------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------------


def test_deleting_a_case_deletes_its_runs_steps_memos_and_approvals():
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        insert_step(connection, run_id, 1)
        insert_step(connection, run_id, 2)
        memo_id = insert_memo(connection, run_id, case_id)
        insert_approval(connection, memo_id, "edited")
        # Another case's rows must stay.
        other_case, other_run = completed_run(connection)
        insert_step(connection, other_run, 1)
        other_memo = insert_memo(connection, other_run, other_case)
        insert_approval(connection, other_memo, "approved")

        # The setup really saved the rows, so the counts after the delete mean something.
        assert count_rows(connection, "agent_runs") == 2
        assert count_rows(connection, "agent_steps") == 3
        assert count_rows(connection, "memos") == 2
        assert count_rows(connection, "memo_approvals") == 2

        connection.execute(text("DELETE FROM credit_cases WHERE id = :id"), {"id": case_id})

        assert count_rows(connection, "agent_runs") == 1
        assert count_rows(connection, "agent_steps") == 1
        assert count_rows(connection, "memos") == 1
        assert count_rows(connection, "memo_approvals") == 1


def test_deleting_a_memo_deletes_its_approvals_but_not_the_run():
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        memo_id = insert_memo(connection, run_id, case_id)
        insert_approval(connection, memo_id, "edited")
        connection.execute(text("DELETE FROM memos WHERE id = :id"), {"id": memo_id})
        assert count_rows(connection, "memo_approvals") == 0
        assert count_rows(connection, "agent_runs") == 1


# ---------------------------------------------------------------------------
# The Python tables match the migration
# ---------------------------------------------------------------------------


def test_run_step_memo_and_approval_through_the_python_model():
    with Session(engine) as session:
        case = CaseRow(company_name="Dubai Star Trading LLC", requested_amount=250000, currency="AED")
        session.add(case)
        session.flush()

        run = AgentRunRow(case_id=case.id, trace_id=uuid4().hex, step_budget=6)
        session.add(run)
        session.flush()
        session.add(
            AgentStepRow(
                run_id=run.id,
                step_number=1,
                tool="get_ratios",
                arguments={},
                outcome="ok",
                progress=True,
                summary={"ratios_with_value": 6},
                tokens_in=100,
                tokens_out=8,
                attempts=1,
                latency_ms=40,
            )
        )
        run.status = "completed"
        run.stop_reason = "completed"
        sections = [{"section": "overview", "claims": [{"template": "x", "citations": []}]}]
        memo = MemoRow(case_id=case.id, run_id=run.id, sections=sections)
        session.add(memo)
        session.flush()
        session.add(
            MemoApprovalRow(
                memo_id=memo.id,
                action="edited",
                reviewer="Layla",
                memo_version=1,
                sections_before=sections,
            )
        )
        session.commit()
        session.refresh(run)
        session.refresh(memo)

        assert run.status == "completed"
        assert run.steps_used == 0
        assert run.tokens_in == 0
        assert run.status_changed_at is not None
        assert len(run.steps) == 1
        assert run.steps[0].summary == {"ratios_with_value": 6}
        assert memo.status == "draft"
        assert memo.version == 1
        assert memo.sections == sections
        assert memo.approved_sections is None
        assert len(memo.approvals) == 1
        assert memo.approvals[0].sections_before == sections


def test_a_new_run_through_the_python_model_starts_queued():
    with Session(engine) as session:
        case = CaseRow(company_name="Dubai Star Trading LLC", requested_amount=1000, currency="AED")
        session.add(case)
        session.flush()
        run = AgentRunRow(case_id=case.id, trace_id=uuid4().hex, step_budget=6)
        session.add(run)
        session.commit()
        session.refresh(run)
        assert run.status == "queued"
        assert run.stop_reason is None


# ---------------------------------------------------------------------------
# API models (Shared contract)
# ---------------------------------------------------------------------------

VALID_EDIT = {
    "reviewer": "  Layla  ",
    "comment": None,
    "version": 1,
    "sections": [
        {
            "section": "overview",
            "claims": [
                {
                    "template": "{case:company_name} asks for {case:requested_amount}.",
                    "citations": [
                        {"case": "loan_request"},
                        {"ratio": "debt_service_coverage"},
                        {"document_id": str(uuid4()), "page": 3},
                    ],
                }
            ],
        }
    ],
}


def test_a_valid_edit_is_read_with_each_citation_kind():
    edit = MemoEdit.model_validate(VALID_EDIT)
    assert edit.reviewer == "Layla"
    citations = edit.sections[0].claims[0].citations
    assert isinstance(citations[0], CaseCitationIn)
    assert isinstance(citations[1], RatioCitationIn)
    assert isinstance(citations[2], DocumentCitationIn)
    assert citations[2].page == 3


@pytest.mark.parametrize(
    "bad_citation",
    [
        {"case": "another"},
        {"ratio": "debt_service_coverage", "page": 1},
        {"document_id": "not-a-uuid", "page": 1},
        {"document_id": "00000000-0000-0000-0000-000000000001", "page": 0},
        {"document_id": "00000000-0000-0000-0000-000000000001"},
        {"case_id": "another-case"},
        {},
    ],
)
def test_a_bad_citation_is_refused(bad_citation):
    body = {
        "reviewer": "Layla",
        "version": 1,
        "sections": [
            {"section": "overview", "claims": [{"template": "x", "citations": [bad_citation]}]}
        ],
    }
    with pytest.raises(ValidationError):
        MemoEdit.model_validate(body)


@pytest.mark.parametrize(
    "change",
    [
        {"reviewer": ""},
        {"reviewer": "   "},
        {"reviewer": "x" * 101},
        {"comment": "x" * 1001},
        {"version": 0},
        {"status": "approved"},
        {"sections": [{"section": "summary", "claims": []}]},
        {"sections": [{"section": "overview", "claims": [], "title": "x"}]},
    ],
)
def test_a_bad_edit_is_refused(change):
    body = dict(VALID_EDIT)
    body.update(change)
    with pytest.raises(ValidationError):
        MemoEdit.model_validate(body)


def test_an_edit_at_the_limits_is_accepted():
    body = dict(VALID_EDIT)
    body.update({"reviewer": "x" * 100, "comment": "y" * 1000})
    edit = MemoEdit.model_validate(body)
    assert len(edit.reviewer) == 100


def test_a_decision_reads_reviewer_comment_and_version():
    decision = MemoDecision.model_validate({"reviewer": " Layla ", "version": 2})
    assert decision.reviewer == "Layla"
    assert decision.comment is None
    assert decision.version == 2


@pytest.mark.parametrize(
    "body",
    [
        {"reviewer": "", "version": 1},
        {"reviewer": "x" * 101, "version": 1},
        {"reviewer": "Layla", "version": 0},
        {"reviewer": "Layla"},
        {"reviewer": "Layla", "version": 1, "comment": "x" * 1001},
        {"reviewer": "Layla", "version": 1, "sections": []},
    ],
)
def test_a_bad_decision_is_refused(body):
    with pytest.raises(ValidationError):
        MemoDecision.model_validate(body)


def test_an_agent_run_shows_the_fixed_limits_and_its_steps():
    with engine.begin() as connection:
        case_id, run_id = completed_run(connection)
        insert_step(connection, run_id, 1)

    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        steps = []
        for step in run.steps:
            steps.append(
                {
                    "agent": step.agent,
                    "agent_label": "Memo agent",
                    "execution": step.execution,
                    "step_number": step.step_number,
                    "tool": step.tool,
                    "arguments": step.arguments,
                    "outcome": step.outcome,
                    "progress": step.progress,
                    "summary": step.summary,
                    "tokens_in": step.tokens_in,
                    "tokens_out": step.tokens_out,
                    "attempts": step.attempts,
                    "latency_ms": step.latency_ms,
                    "created_at": step.created_at,
                }
            )
        detail = AgentRunDetail(
            id=run.id,
            case_id=run.case_id,
            kind=run.kind,
            status=run.status,
            stop_reason=run.stop_reason,
            stop_message="The memo is drafted.",
            stopped_agent=run.stopped_agent,
            trace_id=run.trace_id,
            model=run.model,
            prompt_version=run.prompt_version,
            steps_used=run.steps_used,
            step_budget=run.step_budget,
            most_steps=MOST_STEPS_SHOWN,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            token_budget=TOKEN_BUDGET_SHOWN,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            memo_id=None,
            resumes=0,
            steps=steps,
            agents=[],
        )

    sent = detail.model_dump(mode="json")
    assert sent["most_steps"] == 16
    assert sent["token_budget"] == 60000
    assert sent["steps"][0]["summary"] == {"ratios_with_value": 6}
    assert sent["steps"][0]["outcome"] == "ok"
    # A single run is the memo agent's, with no review agents (spec 08a).
    assert sent["kind"] == "single"
    assert sent["stopped_agent"] is None
    assert sent["agents"] == []
    assert sent["steps"][0]["agent"] == "memo_agent"
    assert sent["steps"][0]["execution"] == 1
    # A run without steps is the list item.
    assert "steps" not in AgentRun.model_fields
