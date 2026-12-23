"""add gemini as an eval run provider

Revision ID: c9e1f4b7a2d6
Revises: b8d2f4a6c913
Create Date: 2026-12-23 20:30:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c9e1f4b7a2d6'
down_revision: Union[str, Sequence[str], None] = 'b8d2f4a6c913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# An eval run against Gemini (spec 11e) is recorded with the provider "gemini".
# The names are written here by hand, so a later change in code does not change this.


def replace_check(providers: str) -> None:
    # A check cannot be changed in place: drop it and add the new one.
    op.drop_constraint('ck_eval_runs_provider', 'eval_runs', type_='check')
    op.create_check_constraint('ck_eval_runs_provider', 'eval_runs', f"provider IN ({providers})")


def upgrade() -> None:
    """Upgrade schema."""
    replace_check("'mock', 'ollama', 'gemini'")


def downgrade() -> None:
    """Downgrade schema."""
    # Nothing is deleted: a Gemini run becomes a real-model run under the old name
    # "ollama" (its llm_model still names the Gemini model).
    op.execute("UPDATE eval_runs SET provider = 'ollama' WHERE provider = 'gemini'")
    replace_check("'mock', 'ollama'")
