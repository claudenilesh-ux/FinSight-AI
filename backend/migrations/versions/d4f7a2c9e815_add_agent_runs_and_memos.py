"""add agent runs and memos

Revision ID: d4f7a2c9e815
Revises: c5e8f1a3d702
Create Date: 2026-12-22 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd4f7a2c9e815'
down_revision: Union[str, Sequence[str], None] = 'c5e8f1a3d702'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every way a run can end (spec 07, R4). Written here by hand, not imported,
# so this migration never changes when the code changes later.
STOP_REASONS_SQL = (
    "'completed', 'finished_incomplete', 'no_ratio_value', 'step_budget', "
    "'no_progress', 'repeated_tool_call', 'timeout', 'token_budget', "
    "'model_unavailable', 'model_output_unusable', 'queue_unavailable', "
    "'interrupted', 'error'"
)


# Spec 07: the agent's runs and steps (its trace), and the credit memo with the
# history of what people did with it.
def upgrade() -> None:
    """Upgrade schema."""
    create_agent_runs_table()
    create_agent_steps_table()
    create_memos_table()
    create_memo_approvals_table()


def create_agent_runs_table() -> None:
    op.create_table(
        'agent_runs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('stop_reason', sa.String(length=40), nullable=True),
        sa.Column('trace_id', sa.String(length=32), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=True),
        sa.Column('prompt_version', sa.String(length=50), nullable=True),
        sa.Column('steps_used', sa.Integer(), server_default='0', nullable=False),
        sa.Column('step_budget', sa.Integer(), nullable=False),
        sa.Column('tokens_in', sa.Integer(), server_default='0', nullable=False),
        sa.Column('tokens_out', sa.Integer(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status_changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'stopped')",
            name='ck_agent_runs_status',
        ),
        sa.CheckConstraint(
            f"stop_reason IN ({STOP_REASONS_SQL})",
            name='ck_agent_runs_stop_reason',
        ),
        # An ended run has a reason; a queued or running run has none.
        sa.CheckConstraint(
            "(status IN ('completed', 'stopped')) = (stop_reason IS NOT NULL)",
            name='ck_agent_runs_reason_when_ended',
        ),
        # coalesce: "NULL = 'completed'" is NULL, which a check would let through.
        sa.CheckConstraint(
            "(status = 'completed') = coalesce(stop_reason = 'completed', false)",
            name='ck_agent_runs_completed_reason',
        ),
        # Deleting a case deletes its runs in the database itself.
        sa.ForeignKeyConstraint(['case_id'], ['credit_cases.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'case_id', name='uq_agent_runs_id_case'),
    )
    # At most one queued or running run per case.
    op.create_index(
        'uq_agent_runs_one_active',
        'agent_runs',
        ['case_id'],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def create_agent_steps_table() -> None:
    op.create_table(
        'agent_steps',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=False),
        sa.Column('step_number', sa.Integer(), nullable=False),
        sa.Column('tool', sa.String(length=40), nullable=True),
        sa.Column('arguments', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('outcome', sa.String(length=20), nullable=False),
        sa.Column('progress', sa.Boolean(), nullable=False),
        sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('tokens_in', sa.Integer(), nullable=False),
        sa.Column('tokens_out', sa.Integer(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('latency_ms', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('step_number >= 1', name='ck_agent_steps_step_number'),
        sa.CheckConstraint(
            "outcome IN ('ok', 'tool_error', 'refused', 'repeated', 'stopped', 'model_error')",
            name='ck_agent_steps_outcome',
        ),
        sa.ForeignKeyConstraint(['run_id'], ['agent_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'step_number', name='uq_agent_steps_run_step'),
    )


def create_memos_table() -> None:
    op.create_table(
        'memos',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False),
        sa.Column('sections', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('approved_sections', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('draft', 'approved', 'rejected')", name='ck_memos_status'),
        sa.CheckConstraint('version >= 1', name='ck_memos_version'),
        # The frozen text exists exactly when the memo is approved.
        sa.CheckConstraint(
            "(status = 'approved') = (approved_sections IS NOT NULL)",
            name='ck_memos_approved_sections',
        ),
        # The memo's run must belong to the memo's case (hard rule 5).
        sa.ForeignKeyConstraint(
            ['run_id', 'case_id'],
            ['agent_runs.id', 'agent_runs.case_id'],
            name='fk_memos_run_case',
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', name='uq_memos_run'),
    )


def create_memo_approvals_table() -> None:
    op.create_table(
        'memo_approvals',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('memo_id', sa.Uuid(), nullable=False),
        sa.Column('action', sa.String(length=20), nullable=False),
        sa.Column('reviewer', sa.String(length=100), nullable=False),
        sa.Column('comment', sa.String(length=1000), nullable=True),
        sa.Column('memo_version', sa.Integer(), nullable=False),
        sa.Column('sections_before', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "action IN ('edited', 'approved', 'rejected')", name='ck_memo_approvals_action'
        ),
        sa.ForeignKeyConstraint(['memo_id'], ['memos.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )


# Undo the change: drop the tables in the reverse order of their links.
# Dropping a table also drops its indexes and constraints.
def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('memo_approvals')
    op.drop_table('memos')
    op.drop_table('agent_steps')
    op.drop_table('agent_runs')
