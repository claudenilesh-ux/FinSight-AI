"""add loan terms

Revision ID: 9c41d7be2a50
Revises: 1ab7041472a6
Create Date: 2026-12-21 15:35:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9c41d7be2a50'
down_revision: Union[str, Sequence[str], None] = '1ab7041472a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Add two columns. They may be empty, because existing cases have no values for them.
def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('credit_cases', sa.Column('loan_months', sa.Integer(), nullable=True))
    op.add_column('credit_cases', sa.Column('interest_rate', sa.Numeric(precision=5, scale=2), nullable=True))
    op.create_check_constraint('ck_credit_cases_loan_months', 'credit_cases', 'loan_months BETWEEN 1 AND 360')
    op.create_check_constraint('ck_credit_cases_interest_rate', 'credit_cases', 'interest_rate BETWEEN 0 AND 100')


# Undo the change. Dropping a column also drops its check.
def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('credit_cases', 'interest_rate')
    op.drop_column('credit_cases', 'loan_months')
