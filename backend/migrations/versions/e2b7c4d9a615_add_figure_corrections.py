"""add figure corrections

Revision ID: e2b7c4d9a615
Revises: a3f6c2e8d914
Create Date: 2026-12-30 05:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e2b7c4d9a615'
down_revision: Union[str, Sequence[str], None] = 'a3f6c2e8d914'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 17: figures an analyst enters by hand, and two new action words in the audit log.
# The words are written here by hand, so a later change of the list in code does not
# change this migration.
OLD_ACTIONS = [
    'case_created', 'document_uploaded', 'document_deleted', 'explanation_asked',
    'question_asked', 'memo_run_started', 'review_run_started', 'memo_edited',
    'memo_approved', 'memo_rejected',
]
NEW_ACTIONS = ['figure_corrected', 'correction_removed']


def sql_list(values: list) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'figure_corrections',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column('figure_name', sa.String(length=50), nullable=False),
        sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('period_end', sa.Date(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("currency IN ('AED', 'USD')", name='ck_figure_corrections_currency'),
        sa.CheckConstraint(
            "char_length(reason) BETWEEN 3 AND 500", name='ck_figure_corrections_reason'
        ),
        sa.ForeignKeyConstraint(['case_id'], ['credit_cases.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    # At most one correction of a figure counts at a time.
    op.create_index(
        'uq_figure_corrections_active',
        'figure_corrections',
        ['case_id', 'figure_name'],
        unique=True,
        postgresql_where=sa.text('removed_at IS NULL'),
    )
    # A check cannot be changed in place: drop it and add the new one.
    op.drop_constraint('ck_audit_events_action', 'audit_events', type_='check')
    op.create_check_constraint(
        'ck_audit_events_action', 'audit_events', f"action IN ({sql_list(OLD_ACTIONS + NEW_ACTIONS)})"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Audit events cannot be deleted, so events with the new words stay. NOT VALID: the
    # old check counts for new rows only.
    op.drop_constraint('ck_audit_events_action', 'audit_events', type_='check')
    op.create_check_constraint(
        'ck_audit_events_action',
        'audit_events',
        f"action IN ({sql_list(OLD_ACTIONS)})",
        postgresql_not_valid=True,
    )
    op.drop_index('uq_figure_corrections_active', table_name='figure_corrections')
    op.drop_table('figure_corrections')
