"""add audit events

Revision ID: a3f6c2e8d914
Revises: d1e5a8c3f702
Create Date: 2026-12-24 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3f6c2e8d914'
down_revision: Union[str, Sequence[str], None] = 'd1e5a8c3f702'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 02b: the audit log of a case. One row per action, never changed afterwards.
# The action words are written here by hand, so a later change of the list in code does
# not change this migration.
ACTIONS = [
    'case_created', 'document_uploaded', 'document_deleted', 'explanation_asked',
    'question_asked', 'memo_run_started', 'review_run_started', 'memo_edited',
    'memo_approved', 'memo_rejected',
]

# The function and the trigger that keep the table append-only (R4).
CREATE_FUNCTION = """
CREATE FUNCTION audit_events_refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit events cannot be changed or deleted';
END;
$$
"""

CREATE_TRIGGER = """
CREATE TRIGGER audit_events_append_only
BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION audit_events_refuse_change()
"""


def sql_list(values: list) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'audit_events',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('seq', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        # No foreign key on purpose: the history outlives the case.
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column(
            'happened_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('clock_timestamp()'),
            nullable=False,
        ),
        sa.Column('actor', sa.Text(), nullable=False),
        sa.Column('action', sa.Text(), nullable=False),
        sa.Column('subject_id', sa.Uuid(), nullable=True),
        sa.Column('detail', sa.Text(), nullable=True),
        sa.CheckConstraint("actor = 'analyst'", name='ck_audit_events_actor'),
        sa.CheckConstraint(f"action IN ({sql_list(ACTIONS)})", name='ck_audit_events_action'),
        sa.CheckConstraint("char_length(detail) <= 255", name='ck_audit_events_detail_length'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('seq', name='uq_audit_events_seq'),
    )
    op.create_index('ix_audit_events_case_seq', 'audit_events', ['case_id', 'seq'])
    # First the function, then the trigger that calls it.
    op.execute(CREATE_FUNCTION)
    op.execute(CREATE_TRIGGER)


def downgrade() -> None:
    """Downgrade schema."""
    # The trigger, the function, then the table.
    op.execute("DROP TRIGGER audit_events_append_only ON audit_events")
    op.execute("DROP FUNCTION audit_events_refuse_change()")
    op.drop_index('ix_audit_events_case_seq', table_name='audit_events')
    op.drop_table('audit_events')
