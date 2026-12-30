"""add case deleted event

Revision ID: b4d9e1f7a326
Revises: e2b7c4d9a615
Create Date: 2026-12-30 15:10:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b4d9e1f7a326'
down_revision: Union[str, Sequence[str], None] = 'e2b7c4d9a615'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 19: one new action word in the audit log. The words are written here by hand, so a
# later change of the list in code does not change this migration.
OLD_ACTIONS = [
    'case_created', 'document_uploaded', 'document_deleted', 'explanation_asked',
    'question_asked', 'memo_run_started', 'review_run_started', 'memo_edited',
    'memo_approved', 'memo_rejected', 'figure_corrected', 'correction_removed',
]
NEW_ACTIONS = ['case_deleted']


def sql_list(values: list) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


def upgrade() -> None:
    """Upgrade schema."""
    # A check cannot be changed in place: drop it and add the new one.
    op.drop_constraint('ck_audit_events_action', 'audit_events', type_='check')
    op.create_check_constraint(
        'ck_audit_events_action', 'audit_events', f"action IN ({sql_list(OLD_ACTIONS + NEW_ACTIONS)})"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Audit events cannot be deleted, so events with the new word stay. NOT VALID: the
    # old check counts for new rows only.
    op.drop_constraint('ck_audit_events_action', 'audit_events', type_='check')
    op.create_check_constraint(
        'ck_audit_events_action',
        'audit_events',
        f"action IN ({sql_list(OLD_ACTIONS)})",
        postgresql_not_valid=True,
    )
