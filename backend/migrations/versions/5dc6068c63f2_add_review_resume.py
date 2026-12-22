"""add review resume

Revision ID: 5dc6068c63f2
Revises: 58e626d95372
Create Date: 2026-12-22 22:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5dc6068c63f2'
down_revision: Union[str, Sequence[str], None] = '58e626d95372'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 08b: a review is resumed at most this many times (MOST_RESUMES), written here
# by hand so this migration never changes when the code changes later.
MOST_RESUMES_SQL = "2"

# The ten statements of langgraph-checkpoint-postgres 3.2.1 (its MIGRATIONS list),
# copied here on purpose ("frozen"), so a library upgrade can never change our schema
# by itself. A test compares this list with the library's and fails when they differ.
# The only change: "CREATE INDEX CONCURRENTLY" became "CREATE INDEX", because Alembic
# runs in one transaction, where CONCURRENTLY is not allowed (the tables are empty).
CHECKPOINT_SQL = [
    'CREATE TABLE IF NOT EXISTS checkpoint_migrations (\n    v INTEGER PRIMARY KEY\n);',
    "CREATE TABLE IF NOT EXISTS checkpoints (\n    thread_id TEXT NOT NULL,\n    checkpoint_ns TEXT NOT NULL DEFAULT '',\n    checkpoint_id TEXT NOT NULL,\n    parent_checkpoint_id TEXT,\n    type TEXT,\n    checkpoint JSONB NOT NULL,\n    metadata JSONB NOT NULL DEFAULT '{}',\n    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)\n);",
    "CREATE TABLE IF NOT EXISTS checkpoint_blobs (\n    thread_id TEXT NOT NULL,\n    checkpoint_ns TEXT NOT NULL DEFAULT '',\n    channel TEXT NOT NULL,\n    version TEXT NOT NULL,\n    type TEXT NOT NULL,\n    blob BYTEA,\n    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)\n);",
    "CREATE TABLE IF NOT EXISTS checkpoint_writes (\n    thread_id TEXT NOT NULL,\n    checkpoint_ns TEXT NOT NULL DEFAULT '',\n    checkpoint_id TEXT NOT NULL,\n    task_id TEXT NOT NULL,\n    idx INTEGER NOT NULL,\n    channel TEXT NOT NULL,\n    type TEXT,\n    blob BYTEA NOT NULL,\n    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)\n);",
    'ALTER TABLE checkpoint_blobs ALTER COLUMN blob DROP not null;',
    'SELECT 1;',
    '\n    CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx ON checkpoints(thread_id);\n    ',
    '\n    CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx ON checkpoint_blobs(thread_id);\n    ',
    '\n    CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx ON checkpoint_writes(thread_id);\n    ',
    "ALTER TABLE checkpoint_writes ADD COLUMN IF NOT EXISTS task_path TEXT NOT NULL DEFAULT '';",
]


# Spec 08b: a review run gets a lease (which job may write it), a resume count and a
# claim count; LangGraph's checkpoint tables keep the graph's state between jobs.
def upgrade() -> None:
    """Upgrade schema."""
    add_run_columns()
    create_checkpoint_tables()


def add_run_columns() -> None:
    # Existing runs get no lease, 0 resumes and 0 claims (the server defaults).
    op.add_column('agent_runs', sa.Column('lease_token', sa.Uuid(), nullable=True))
    op.add_column(
        'agent_runs', sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        'agent_runs',
        sa.Column('resumes', sa.Integer(), server_default='0', nullable=False),
    )
    op.add_column(
        'agent_runs',
        sa.Column('claims', sa.Integer(), server_default='0', nullable=False),
    )
    op.create_check_constraint(
        'ck_agent_runs_resumes',
        'agent_runs',
        f"resumes >= 0 AND resumes <= {MOST_RESUMES_SQL}",
    )
    op.create_check_constraint('ck_agent_runs_claims', 'agent_runs', 'claims >= 0')
    # Only a review has a lease, a resume or a claim; a single run never does.
    op.create_check_constraint(
        'ck_agent_runs_lease_kind',
        'agent_runs',
        "kind = 'review' OR (lease_token IS NULL AND lease_until IS NULL "
        "AND resumes = 0 AND claims = 0)",
    )


def create_checkpoint_tables() -> None:
    # Run the library's statements in order, as its own setup() would.
    for statement in CHECKPOINT_SQL:
        op.execute(statement)
    # Record every library migration as done, so the library's setup() finds nothing to do.
    for version in range(len(CHECKPOINT_SQL)):
        op.execute(sa.text("INSERT INTO checkpoint_migrations (v) VALUES (:v)").bindparams(v=version))


# Undo the change: drop the checkpoint tables first, then the run columns and checks.
def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "DROP TABLE IF EXISTS checkpoint_writes, checkpoint_blobs, checkpoints, "
        "checkpoint_migrations"
    )
    op.drop_constraint('ck_agent_runs_lease_kind', 'agent_runs', type_='check')
    op.drop_constraint('ck_agent_runs_claims', 'agent_runs', type_='check')
    op.drop_constraint('ck_agent_runs_resumes', 'agent_runs', type_='check')
    op.drop_column('agent_runs', 'claims')
    op.drop_column('agent_runs', 'resumes')
    op.drop_column('agent_runs', 'lease_until')
    op.drop_column('agent_runs', 'lease_token')
