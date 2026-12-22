"""add review runs

Revision ID: 58e626d95372
Revises: d4f7a2c9e815
Create Date: 2026-12-22 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '58e626d95372'
down_revision: Union[str, Sequence[str], None] = 'd4f7a2c9e815'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# All names below are written here by hand, not imported, so this migration never
# changes when the code changes later.

# Spec 07's thirteen run stop reasons (what the downgrade puts back).
OLD_STOP_REASONS_SQL = (
    "'completed', 'finished_incomplete', 'no_ratio_value', 'step_budget', "
    "'no_progress', 'repeated_tool_call', 'timeout', 'token_budget', "
    "'model_unavailable', 'model_output_unusable', 'queue_unavailable', "
    "'interrupted', 'error'"
)

# Spec 08a adds two run stop reasons at the end: fifteen in all.
NEW_STOP_REASONS_SQL = OLD_STOP_REASONS_SQL + ", 'agent_stopped', 'critic_rounds'"

# The six agents of a review (spec 08a, REVIEW_AGENTS).
REVIEW_AGENTS_SQL = (
    "'balance_sheet_analyst', 'profit_and_loss_analyst', 'cash_flow_analyst', "
    "'risk_analyst', 'writer', 'critic'"
)

# The agent of a step: spec 07's single agent or one of the review's.
STEP_AGENTS_SQL = "'memo_agent', " + REVIEW_AGENTS_SQL

# How one agent's execution can end (spec 08a, AGENT_TASK_STOP_REASONS).
TASK_STOP_REASONS_SQL = (
    "'completed', 'skipped', 'step_budget', 'no_progress', 'repeated_tool_call', "
    "'timeout', 'token_budget', 'model_unavailable', 'model_output_unusable', "
    "'sent_back', 'critic_rounds', 'interrupted', 'error'"
)


# Spec 08a: a run is "single" (spec 07) or "review" (a team of agents); each step
# names its agent and execution; agent_tasks keeps one row per agent execution.
def upgrade() -> None:
    """Upgrade schema."""
    add_run_columns()
    add_step_columns()
    create_agent_tasks_table()


def add_run_columns() -> None:
    # The server default gives every existing run the kind "single".
    op.add_column(
        'agent_runs',
        sa.Column('kind', sa.String(length=10), server_default='single', nullable=False),
    )
    op.add_column('agent_runs', sa.Column('stopped_agent', sa.String(length=40), nullable=True))
    op.create_check_constraint(
        'ck_agent_runs_kind', 'agent_runs', "kind IN ('single', 'review')"
    )
    op.create_check_constraint(
        'ck_agent_runs_stopped_agent', 'agent_runs', f"stopped_agent IN ({REVIEW_AGENTS_SQL})"
    )
    # The stopped agent is named exactly when the reason is "agent_stopped".
    op.create_check_constraint(
        'ck_agent_runs_stopped_agent_reason',
        'agent_runs',
        "(stopped_agent IS NOT NULL) = coalesce(stop_reason = 'agent_stopped', false)",
    )
    # A check cannot be changed in place: drop it and add the longer one.
    op.drop_constraint('ck_agent_runs_stop_reason', 'agent_runs', type_='check')
    op.create_check_constraint(
        'ck_agent_runs_stop_reason', 'agent_runs', f"stop_reason IN ({NEW_STOP_REASONS_SQL})"
    )


def add_step_columns() -> None:
    # The server defaults make every existing step the memo agent's first execution.
    op.add_column(
        'agent_steps',
        sa.Column('agent', sa.String(length=40), server_default='memo_agent', nullable=False),
    )
    op.add_column(
        'agent_steps',
        sa.Column('execution', sa.Integer(), server_default='1', nullable=False),
    )
    op.create_check_constraint(
        'ck_agent_steps_agent', 'agent_steps', f"agent IN ({STEP_AGENTS_SQL})"
    )
    op.create_check_constraint('ck_agent_steps_execution', 'agent_steps', 'execution >= 1')
    # Each agent counts its own steps: the unique rule keeps its name, with more columns.
    op.drop_constraint('uq_agent_steps_run_step', 'agent_steps', type_='unique')
    op.create_unique_constraint(
        'uq_agent_steps_run_step',
        'agent_steps',
        ['run_id', 'agent', 'execution', 'step_number'],
    )


def create_agent_tasks_table() -> None:
    op.create_table(
        'agent_tasks',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=False),
        sa.Column('agent', sa.String(length=40), nullable=False),
        sa.Column('execution', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('stop_reason', sa.String(length=40), nullable=True),
        sa.Column('steps_used', sa.Integer(), server_default='0', nullable=False),
        sa.Column('step_budget', sa.Integer(), server_default='0', nullable=False),
        sa.Column('tokens_in', sa.Integer(), server_default='0', nullable=False),
        sa.Column('tokens_out', sa.Integer(), server_default='0', nullable=False),
        sa.Column('model', sa.String(), nullable=True),
        sa.Column('prompt_version', sa.String(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"agent IN ({REVIEW_AGENTS_SQL})", name='ck_agent_tasks_agent'),
        sa.CheckConstraint('execution >= 1', name='ck_agent_tasks_execution'),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'stopped', 'skipped')",
            name='ck_agent_tasks_status',
        ),
        sa.CheckConstraint(
            f"stop_reason IN ({TASK_STOP_REASONS_SQL})", name='ck_agent_tasks_stop_reason'
        ),
        # A running task has no reason and no end time; an ended task has both.
        sa.CheckConstraint(
            "(status = 'running') = (stop_reason IS NULL)",
            name='ck_agent_tasks_reason_when_running',
        ),
        sa.CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)",
            name='ck_agent_tasks_finished_when_running',
        ),
        # coalesce: "NULL = 'completed'" is NULL, which a check would let through.
        sa.CheckConstraint(
            "(status = 'completed') = coalesce(stop_reason = 'completed', false)",
            name='ck_agent_tasks_completed_reason',
        ),
        sa.CheckConstraint(
            "(status = 'skipped') = coalesce(stop_reason = 'skipped', false)",
            name='ck_agent_tasks_skipped_reason',
        ),
        # Deleting a run deletes its tasks in the database itself.
        sa.ForeignKeyConstraint(['run_id'], ['agent_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'run_id', 'agent', 'execution', name='uq_agent_tasks_run_agent_execution'
        ),
    )


# Undo the change. Review runs cannot exist in spec 07's schema, so they are deleted
# first (their steps, tasks and memos go with them, ON DELETE CASCADE). The single
# runs stay, and spec 07's rules are put back, so a downgrade never fails on a review row.
def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM agent_runs WHERE kind = 'review'")
    op.drop_table('agent_tasks')

    op.drop_constraint('uq_agent_steps_run_step', 'agent_steps', type_='unique')
    op.create_unique_constraint(
        'uq_agent_steps_run_step', 'agent_steps', ['run_id', 'step_number']
    )
    op.drop_constraint('ck_agent_steps_execution', 'agent_steps', type_='check')
    op.drop_constraint('ck_agent_steps_agent', 'agent_steps', type_='check')
    op.drop_column('agent_steps', 'execution')
    op.drop_column('agent_steps', 'agent')

    op.drop_constraint('ck_agent_runs_stop_reason', 'agent_runs', type_='check')
    op.create_check_constraint(
        'ck_agent_runs_stop_reason', 'agent_runs', f"stop_reason IN ({OLD_STOP_REASONS_SQL})"
    )
    op.drop_constraint('ck_agent_runs_stopped_agent_reason', 'agent_runs', type_='check')
    op.drop_constraint('ck_agent_runs_stopped_agent', 'agent_runs', type_='check')
    op.drop_constraint('ck_agent_runs_kind', 'agent_runs', type_='check')
    op.drop_column('agent_runs', 'stopped_agent')
    op.drop_column('agent_runs', 'kind')
