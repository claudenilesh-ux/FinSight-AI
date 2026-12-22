"""The spec 08b migration: the lease, resume and claim columns of a review run (R2), the
four checkpoint tables of LangGraph (R3) and the test database's cleaning (R4)."""

# conftest.py has already pointed DATABASE_URL at finsight_test and upgraded it to head,
# and empties every table before each test.

import importlib.util
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.base import MIGRATIONS
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from agents.review_agents import MOST_RESUMES
from conftest import empty_checkpoint_tables
from database.connection import engine
from database.tables import CHECKPOINT_TABLES, AgentRunRow

# The revision before this migration (spec 08a, review runs).
PREVIOUS_REVISION = "58e626d95372"

ALEMBIC_CONFIG = Config(Path(__file__).parents[1] / "alembic.ini")

MIGRATION_FOLDER = Path(__file__).parents[1] / "migrations" / "versions"

# The three thread indexes the library's migrations 6 to 8 create.
THREAD_INDEXES = [
    "checkpoints_thread_id_idx",
    "checkpoint_blobs_thread_id_idx",
    "checkpoint_writes_thread_id_idx",
]

# The four run columns of this migration.
NEW_RUN_COLUMNS = ["lease_token", "lease_until", "resumes", "claims"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def migration_file() -> Path:
    found = list(MIGRATION_FOLDER.glob("*_add_review_resume.py"))
    assert len(found) == 1
    return found[0]


def load_migration_module():
    path = migration_file()
    spec = importlib.util.spec_from_file_location("add_review_resume", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def table_names() -> list[str]:
    with engine.connect() as connection:
        return inspect(connection).get_table_names()


def column_names(table: str) -> list[str]:
    with engine.connect() as connection:
        names = []
        for column in inspect(connection).get_columns(table):
            names.append(column["name"])
        return names


def check_names(table: str) -> list[str]:
    with engine.connect() as connection:
        names = []
        for check in inspect(connection).get_check_constraints(table):
            names.append(check["name"])
        return names


def index_names() -> list[str]:
    with engine.connect() as connection:
        return list(connection.scalars(text("SELECT indexname FROM pg_indexes")).all())


def migration_versions() -> list[int]:
    with engine.connect() as connection:
        return list(connection.scalars(text("SELECT v FROM checkpoint_migrations ORDER BY v")))


def count_rows(connection, table: str) -> int:
    return connection.scalar(text(f"SELECT count(*) FROM {table}"))


# The columns of the four checkpoint tables, to see that setup() changes none.
def checkpoint_schema() -> list[tuple]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT table_name, column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_name IN ('checkpoint_migrations', 'checkpoints', "
                "'checkpoint_blobs', 'checkpoint_writes') "
                "ORDER BY table_name, column_name"
            )
        ).all()
    schema = []
    for row in rows:
        schema.append(tuple(row))
    return schema


def psycopg_url() -> str:
    """The test database's URL in the form psycopg accepts (no "+psycopg" driver)."""
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def insert_case(connection) -> object:
    case_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO credit_cases (id, company_name, requested_amount, currency, status) "
            "VALUES (:id, 'Dubai Star Trading LLC', 1000, 'AED', 'draft')"
        ),
        {"id": case_id},
    )
    return case_id


def insert_run(connection, case_id, kind: str = "review", **columns) -> object:
    """A queued run; any of the four new columns can be given."""
    run_id = uuid4()
    names = ["id", "case_id", "kind", "status", "trace_id", "step_budget"]
    values = {
        "id": run_id,
        "case_id": case_id,
        "kind": kind,
        "status": "queued",
        "trace_id": uuid4().hex,
        "step_budget": 32,
    }
    for name, value in columns.items():
        if name not in values:
            names.append(name)
        values[name] = value
    placeholders = []
    for name in names:
        placeholders.append(f":{name}")
    connection.execute(
        text(f"INSERT INTO agent_runs ({', '.join(names)}) VALUES ({', '.join(placeholders)})"),
        values,
    )
    return run_id


def insert_checkpoint_rows(connection, thread_id: str) -> None:
    """One row in each of the three checkpoint data tables."""
    connection.execute(
        text(
            "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
            "VALUES (:thread, 'c1', '{}')"
        ),
        {"thread": thread_id},
    )
    connection.execute(
        text(
            "INSERT INTO checkpoint_blobs (thread_id, channel, version, type, blob) "
            "VALUES (:thread, 'findings', '1', 'msgpack', 'x')"
        ),
        {"thread": thread_id},
    )
    connection.execute(
        text(
            "INSERT INTO checkpoint_writes (thread_id, checkpoint_id, task_id, idx, channel, blob) "
            "VALUES (:thread, 'c1', 't1', 0, 'findings', 'x')"
        ),
        {"thread": thread_id},
    )


def count_checkpoint_data_rows(connection) -> int:
    total = 0
    for table in ["checkpoints", "checkpoint_blobs", "checkpoint_writes"]:
        total = total + count_rows(connection, table)
    return total


@pytest.fixture
def back_at_head_afterwards():
    """Always leave the database at head, even when an assertion fails."""
    try:
        yield
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


# ---------------------------------------------------------------------------
# The migration file
# ---------------------------------------------------------------------------


def test_the_migration_follows_the_review_runs_migration():
    source = migration_file().read_text()
    assert f"down_revision: Union[str, Sequence[str], None] = '{PREVIOUS_REVISION}'" in source


def test_the_frozen_sql_is_the_librarys_without_concurrently():
    """Fails when a library upgrade adds or changes one of its migrations."""
    expected = []
    for statement in MIGRATIONS:
        expected.append(statement.replace("CREATE INDEX CONCURRENTLY", "CREATE INDEX"))
    assert load_migration_module().CHECKPOINT_SQL == expected
    assert len(expected) == 10


def test_the_migration_does_not_import_langgraph_or_our_code():
    """Frozen: the migration never changes when the library or the code changes."""
    source = migration_file().read_text()
    assert "import langgraph" not in source
    assert "from langgraph" not in source
    assert "from agents" not in source
    assert "from database" not in source
    for statement in load_migration_module().CHECKPOINT_SQL:
        assert "CONCURRENTLY" not in statement


def test_the_python_tables_name_the_four_checkpoint_tables():
    assert CHECKPOINT_TABLES == (
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    )


def test_the_python_check_uses_most_resumes():
    assert MOST_RESUMES == 2
    checks = {}
    for constraint in AgentRunRow.__table__.constraints:
        if constraint.name is not None:
            checks[constraint.name] = constraint
    assert str(checks["ck_agent_runs_resumes"].sqltext) == "resumes >= 0 AND resumes <= 2"


# ---------------------------------------------------------------------------
# Upgrade, downgrade, alembic check
# ---------------------------------------------------------------------------


def test_upgrade_downgrade_upgrade(back_at_head_afterwards):
    for table in CHECKPOINT_TABLES:
        assert table in table_names()
    for column in NEW_RUN_COLUMNS:
        assert column in column_names("agent_runs")

    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    for table in CHECKPOINT_TABLES:
        assert table not in table_names()
    for column in NEW_RUN_COLUMNS:
        assert column not in column_names("agent_runs")
    checks = check_names("agent_runs")
    assert "ck_agent_runs_resumes" not in checks
    assert "ck_agent_runs_claims" not in checks
    assert "ck_agent_runs_lease_kind" not in checks

    command.upgrade(ALEMBIC_CONFIG, "head")
    for table in CHECKPOINT_TABLES:
        assert table in table_names()
    for column in NEW_RUN_COLUMNS:
        assert column in column_names("agent_runs")
    checks = check_names("agent_runs")
    assert "ck_agent_runs_resumes" in checks
    assert "ck_agent_runs_claims" in checks
    assert "ck_agent_runs_lease_kind" in checks
    assert migration_versions() == list(range(10))


def test_after_upgrade_the_tables_indexes_and_versions_exist():
    for table in CHECKPOINT_TABLES:
        assert table in table_names()
    indexes = index_names()
    for index in THREAD_INDEXES:
        assert index in indexes
    assert migration_versions() == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
    # Migration 9 of the library added this column.
    assert "task_path" in column_names("checkpoint_writes")


def test_the_librarys_setup_finds_nothing_to_do():
    """The tables come from Alembic; setup() must add no row and change no table."""
    schema_before = checkpoint_schema()
    indexes_before = index_names()
    assert len(schema_before) > 0

    with psycopg.connect(psycopg_url(), autocommit=True) as connection:
        PostgresSaver(connection).setup()

    assert migration_versions() == list(range(10))
    assert checkpoint_schema() == schema_before
    assert sorted(index_names()) == sorted(indexes_before)


def test_an_existing_review_keeps_its_values_through_the_upgrade(back_at_head_afterwards):
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    with engine.begin() as connection:
        case_id = insert_case(connection)
        review = insert_run(connection, case_id, "review")
        single = insert_run(connection, case_id, "single", status="completed", stop_reason="completed")
        assert count_rows(connection, "agent_runs") == 2

    command.upgrade(ALEMBIC_CONFIG, "head")

    with engine.connect() as connection:
        for run_id, kind, status in [(review, "review", "queued"), (single, "single", "completed")]:
            row = connection.execute(
                text(
                    "SELECT kind, status, lease_token, lease_until, resumes, claims "
                    "FROM agent_runs WHERE id = :id"
                ),
                {"id": run_id},
            ).one()
            assert row.kind == kind
            assert row.status == status
            assert row.lease_token is None
            assert row.lease_until is None
            assert row.resumes == 0
            assert row.claims == 0


def test_alembic_check_finds_no_difference():
    """The Python tables and the migrations agree; include_object skips the checkpoint tables."""
    command.check(ALEMBIC_CONFIG)


def test_the_alembic_environment_skips_only_the_checkpoint_tables():
    source = (Path(__file__).parents[1] / "migrations" / "env.py").read_text()
    assert "include_object=include_object" in source


# ---------------------------------------------------------------------------
# The checks on agent_runs
# ---------------------------------------------------------------------------

BAD_RUNS = [
    ("review", {"resumes": -1}, "ck_agent_runs_resumes"),
    ("review", {"resumes": 3}, "ck_agent_runs_resumes"),
    ("review", {"claims": -1}, "ck_agent_runs_claims"),
    ("single", {"lease_token": uuid4()}, "ck_agent_runs_lease_kind"),
    ("single", {"lease_until": datetime.now(timezone.utc)}, "ck_agent_runs_lease_kind"),
    ("single", {"resumes": 1}, "ck_agent_runs_lease_kind"),
    ("single", {"claims": 1}, "ck_agent_runs_lease_kind"),
]


@pytest.mark.parametrize("kind, columns, check", BAD_RUNS)
def test_each_check_refuses_its_bad_run(kind, columns, check):
    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            case_id = insert_case(connection)
            insert_run(connection, case_id, kind, **columns)
    assert check in str(error.value)


@pytest.mark.parametrize("resumes", [0, 1, 2])
def test_a_review_with_a_lease_accepts_each_resume_count(resumes):
    token = uuid4()
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = insert_run(
            connection,
            case_id,
            "review",
            lease_token=token,
            lease_until=datetime.now(timezone.utc),
            resumes=resumes,
        )
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT lease_token, resumes FROM agent_runs WHERE id = :id"), {"id": run_id}
        ).one()
    assert row.lease_token == token
    assert row.resumes == resumes


def test_a_review_accepts_many_claims():
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = insert_run(connection, case_id, "review", claims=5)
    with engine.connect() as connection:
        claims = connection.scalar(text("SELECT claims FROM agent_runs WHERE id = :id"), {"id": run_id})
    assert claims == 5


def test_a_single_run_without_lease_or_counts_is_accepted():
    with engine.begin() as connection:
        case_id = insert_case(connection)
        run_id = insert_run(connection, case_id, "single")
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT resumes, claims FROM agent_runs WHERE id = :id"), {"id": run_id}
        ).one()
    assert row.resumes == 0
    assert row.claims == 0


# ---------------------------------------------------------------------------
# R4: conftest empties the checkpoint tables, also when they do not exist
# ---------------------------------------------------------------------------


def test_empty_checkpoint_tables_empties_the_data_but_keeps_the_versions():
    thread_id = str(uuid4())
    with engine.begin() as connection:
        insert_checkpoint_rows(connection, thread_id)
        assert count_checkpoint_data_rows(connection) == 3

    with engine.begin() as connection:
        empty_checkpoint_tables(connection)

    with engine.connect() as connection:
        assert count_checkpoint_data_rows(connection) == 0
    assert migration_versions() == list(range(10))


def test_empty_checkpoint_tables_works_below_this_migration(back_at_head_afterwards):
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    assert "checkpoints" not in table_names()
    # The tables do not exist: nothing to empty, and no error.
    with engine.begin() as connection:
        empty_checkpoint_tables(connection)

    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        insert_checkpoint_rows(connection, str(uuid4()))
        assert count_checkpoint_data_rows(connection) == 3
    with engine.begin() as connection:
        empty_checkpoint_tables(connection)
    with engine.connect() as connection:
        assert count_checkpoint_data_rows(connection) == 0
