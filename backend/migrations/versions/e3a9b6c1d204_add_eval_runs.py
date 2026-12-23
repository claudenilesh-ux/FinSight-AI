"""add eval runs

Revision ID: e3a9b6c1d204
Revises: 5dc6068c63f2
Create Date: 2026-12-22 23:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e3a9b6c1d204'
down_revision: Union[str, Sequence[str], None] = '5dc6068c63f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 09a: the eval history. One eval_runs row per run of evals/run.py, and one
# eval_scores row per metric of that run.
def upgrade() -> None:
    """Upgrade schema."""
    create_eval_runs_table()
    create_eval_scores_table()


def create_eval_runs_table() -> None:
    op.create_table(
        'eval_runs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('duration_seconds', sa.Numeric(precision=10, scale=1), nullable=False),
        sa.Column('git_commit', sa.String(length=40), nullable=True),
        sa.Column('git_dirty', sa.Boolean(), nullable=True),
        sa.Column('provider', sa.String(length=20), nullable=False),
        sa.Column('llm_model', sa.String(length=100), nullable=False),
        sa.Column('embedding_model', sa.String(length=100), nullable=False),
        sa.Column('prompt_versions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('suites', postgresql.ARRAY(sa.String(length=30)), nullable=False),
        sa.Column('full_run', sa.Boolean(), nullable=False),
        sa.Column('prompts_folder_default', sa.Boolean(), nullable=False),
        sa.Column('suite_seconds', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('rows_passed', sa.Integer(), nullable=False),
        sa.Column('rows_total', sa.Integer(), nullable=False),
        sa.Column('passed', sa.Boolean(), nullable=False),
        sa.Column('gate_result', sa.String(length=10), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("finished_at >= started_at", name='ck_eval_runs_times'),
        sa.CheckConstraint("duration_seconds >= 0", name='ck_eval_runs_duration'),
        sa.CheckConstraint(
            "git_commit IS NULL OR git_commit ~ '^[0-9a-f]{40}$'",
            name='ck_eval_runs_git_commit',
        ),
        sa.CheckConstraint("provider IN ('mock', 'ollama')", name='ck_eval_runs_provider'),
        sa.CheckConstraint("cardinality(suites) > 0", name='ck_eval_runs_suites'),
        sa.CheckConstraint(
            "rows_passed >= 0 AND rows_passed <= rows_total", name='ck_eval_runs_rows'
        ),
        sa.CheckConstraint(
            "gate_result IS NULL OR gate_result IN ('pass', 'fail', 'error')",
            name='ck_eval_runs_gate_result',
        ),
        sa.PrimaryKeyConstraint('id'),
    )


def create_eval_scores_table() -> None:
    op.create_table(
        'eval_scores',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=False),
        sa.Column('suite', sa.String(length=30), nullable=False),
        sa.Column('metric', sa.String(length=60), nullable=False),
        sa.Column('value', sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column('pass_mark', sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column('detail', sa.String(length=100), nullable=False),
        sa.Column('higher_is_better', sa.Boolean(), nullable=False),
        sa.Column('passed', sa.Boolean(), nullable=True),
        sa.CheckConstraint("suite ~ '^[a-z0-9_]+$'", name='ck_eval_scores_suite'),
        sa.CheckConstraint("metric ~ '^[a-z0-9_]+$'", name='ck_eval_scores_metric'),
        sa.CheckConstraint(
            "value NOT IN ('NaN', 'Infinity', '-Infinity')", name='ck_eval_scores_value_finite'
        ),
        sa.CheckConstraint(
            "pass_mark NOT IN ('NaN', 'Infinity', '-Infinity')",
            name='ck_eval_scores_pass_mark_finite',
        ),
        # A score has a pass or fail exactly when it has a pass mark.
        sa.CheckConstraint(
            "(pass_mark IS NULL) = (passed IS NULL)", name='ck_eval_scores_passed'
        ),
        # Deleting a run deletes its scores in the database itself.
        sa.ForeignKeyConstraint(['run_id'], ['eval_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'suite', 'metric', name='uq_eval_scores_run_suite_metric'),
    )
    op.create_index(op.f('ix_eval_scores_run_id'), 'eval_scores', ['run_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_eval_scores_run_id'), table_name='eval_scores')
    op.drop_table('eval_scores')
    op.drop_table('eval_runs')
