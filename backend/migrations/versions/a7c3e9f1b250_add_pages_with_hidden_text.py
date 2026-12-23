"""add pages with hidden text

Revision ID: a7c3e9f1b250
Revises: e3a9b6c1d204
Create Date: 2026-12-23 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e9f1b250'
down_revision: Union[str, Sequence[str], None] = 'e3a9b6c1d204'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 10b, R4: the pages whose hidden text was removed when the document was read.
# Documents read before this migration get the server default, an empty list.
def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'case_documents',
        sa.Column(
            'pages_with_hidden_text',
            sa.ARRAY(sa.Integer()),
            server_default='{}',
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('case_documents', 'pages_with_hidden_text')
