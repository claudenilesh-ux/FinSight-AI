"""add ocr page lists

Revision ID: f4b8d2a6c913
Revises: d1e5a8c3f702
Create Date: 2026-12-24 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f4b8d2a6c913'
down_revision: Union[str, Sequence[str], None] = 'd1e5a8c3f702'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Spec 03a, R9: the scanned pages read by OCR, and the scanned pages that were not read.
# Documents read before this migration get the server default, an empty list.
def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'case_documents',
        sa.Column(
            'pages_read_by_ocr',
            sa.ARRAY(sa.Integer()),
            server_default='{}',
            nullable=False,
        ),
    )
    op.add_column(
        'case_documents',
        sa.Column(
            'pages_without_ocr',
            sa.ARRAY(sa.Integer()),
            server_default='{}',
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('case_documents', 'pages_without_ocr')
    op.drop_column('case_documents', 'pages_read_by_ocr')
