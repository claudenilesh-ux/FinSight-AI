"""add the case_budget stop reason

Revision ID: b8d2f4a6c913
Revises: a7c3e9f1b250
Create Date: 2026-12-23 17:30:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b8d2f4a6c913'
down_revision: Union[str, Sequence[str], None] = 'a7c3e9f1b250'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# A memo run or a review agent that stops because the case used its daily token
# budget (spec 11b) gets its own reason, "case_budget", instead of "model_unavailable".
# The names are written here by hand, so a later change of the lists in code does not
# change this migration.
OLD_RUN_REASONS = [
    'completed', 'finished_incomplete', 'no_ratio_value', 'step_budget', 'no_progress',
    'repeated_tool_call', 'timeout', 'token_budget', 'model_unavailable',
    'model_output_unusable', 'queue_unavailable', 'interrupted', 'error', 'agent_stopped',
    'critic_rounds',
]
OLD_TASK_REASONS = [
    'completed', 'skipped', 'step_budget', 'no_progress', 'repeated_tool_call', 'timeout',
    'token_budget', 'model_unavailable', 'model_output_unusable', 'sent_back',
    'critic_rounds', 'interrupted', 'error',
]


def sql_list(values: list) -> str:
    quoted = []
    for value in values:
        quoted.append(f"'{value}'")
    return ", ".join(quoted)


def replace_check(table: str, name: str, reasons: list) -> None:
    # A check cannot be changed in place: drop it and add the new one.
    op.drop_constraint(name, table, type_='check')
    op.create_check_constraint(name, table, f"stop_reason IN ({sql_list(reasons)})")


def upgrade() -> None:
    """Upgrade schema."""
    replace_check('agent_runs', 'ck_agent_runs_stop_reason', OLD_RUN_REASONS + ['case_budget'])
    replace_check('agent_tasks', 'ck_agent_tasks_stop_reason', OLD_TASK_REASONS + ['case_budget'])


def downgrade() -> None:
    """Downgrade schema."""
    # Rows with the new reason would break the old check: they become "model_unavailable",
    # which is what they were called before this migration.
    op.execute("UPDATE agent_runs SET stop_reason = 'model_unavailable' WHERE stop_reason = 'case_budget'")
    op.execute("UPDATE agent_tasks SET stop_reason = 'model_unavailable' WHERE stop_reason = 'case_budget'")
    replace_check('agent_runs', 'ck_agent_runs_stop_reason', OLD_RUN_REASONS)
    replace_check('agent_tasks', 'ck_agent_tasks_stop_reason', OLD_TASK_REASONS)
