# The migration of spec 19: the audit log's new action word.
# Through the lock, like every backend test: conftest.py empties finsight_test first.

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database.connection import engine
from test_migration_audit import (  # noqa: F401 (fixture)
    ALEMBIC_CONFIG,
    back_at_head_afterwards,
    insert_event,
)

BEFORE = "e2b7c4d9a615"


def test_down_and_up_keep_the_history(back_at_head_afterwards):  # noqa: F811
    with engine.begin() as connection:
        insert_event(connection, "case_deleted")
    command.downgrade(ALEMBIC_CONFIG, BEFORE)
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT count(*) FROM audit_events")) == 1
        insert_event(connection, "correction_removed")
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            insert_event(connection, "case_deleted")
    command.upgrade(ALEMBIC_CONFIG, "head")
    with engine.begin() as connection:
        insert_event(connection, "case_deleted")
