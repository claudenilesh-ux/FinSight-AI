# The migration of spec 17: the table, its checks, and the audit log's new action words.
# Through the lock, like every backend test: conftest.py empties finsight_test first.

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database.connection import engine
from test_documents import new_case
from test_migration_audit import (  # noqa: F401 (fixture)
    ALEMBIC_CONFIG,
    back_at_head_afterwards,
    insert_event,
)

BEFORE = "a3f6c2e8d914"
INSERT = text(
    "INSERT INTO figure_corrections (id, case_id, figure_name, amount, currency, period_end, "
    "reason, created_at) VALUES (gen_random_uuid(), :case_id, 'revenue', 1, :currency, "
    "'2025-12-31', :reason, now())"
)


def insert(connection, case_id, currency="AED", reason="From page 2"):
    connection.execute(INSERT, {"case_id": case_id, "currency": currency, "reason": reason})


@pytest.mark.parametrize("changes", [{"currency": "SAR"}, {"reason": "ab"}, {"reason": "x" * 501}])
def test_the_checks_refuse_wrong_rows(changes):
    case_id = new_case()
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert(connection, case_id, **changes)


def test_only_one_correction_of_a_figure_counts():
    case_id = new_case()
    with engine.begin() as connection:
        insert(connection, case_id)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert(connection, case_id)
    with engine.begin() as connection:
        connection.execute(text("UPDATE figure_corrections SET removed_at = now()"))
        insert(connection, case_id)


def test_down_and_up_keep_the_history(back_at_head_afterwards):  # noqa: F811
    with engine.begin() as connection:
        insert_event(connection, "figure_corrected")
    command.downgrade(ALEMBIC_CONFIG, BEFORE)
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT to_regclass('figure_corrections')")) is None
        assert connection.scalar(text("SELECT count(*) FROM audit_events")) == 1
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_event(connection, "figure_corrected")
    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        insert_event(connection, "correction_removed")
