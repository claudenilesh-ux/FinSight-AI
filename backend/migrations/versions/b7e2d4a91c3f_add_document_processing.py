"""add document processing status

Revision ID: b7e2d4a91c3f
Revises: 9c41d7be2a50
Create Date: 2026-12-21 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7e2d4a91c3f'
down_revision: Union[str, Sequence[str], None] = '9c41d7be2a50'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The name PostgreSQL gave the pages foreign key when the table was created.
PAGES_FOREIGN_KEY = 'document_pages_document_id_fkey'


# Uploaded PDFs are now read by a background job, so each document gets a status.
def upgrade() -> None:
    """Upgrade schema."""
    # Documents that already exist were read during their upload, so they start "ready".
    op.add_column('case_documents', sa.Column('status', sa.String(length=20), server_default='ready', nullable=False))
    op.add_column('case_documents', sa.Column('error', sa.String(length=300), nullable=True))
    op.add_column('case_documents', sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('case_documents', sa.Column('tries', sa.Integer(), server_default='0', nullable=False))
    op.add_column('case_documents', sa.Column('status_changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.create_check_constraint(
        'ck_case_documents_status',
        'case_documents',
        "status IN ('queued', 'processing', 'ready', 'failed')",
    )

    # For old rows, the status last changed when the file was uploaded.
    op.execute('UPDATE case_documents SET status_changed_at = uploaded_at')

    # A new upload has no page count until the job has read it.
    op.alter_column('case_documents', 'page_count', existing_type=sa.Integer(), nullable=True)

    # Deleting a document now deletes its pages in the database itself.
    op.drop_constraint(PAGES_FOREIGN_KEY, 'document_pages', type_='foreignkey')
    op.create_foreign_key(
        PAGES_FOREIGN_KEY,
        'document_pages',
        'case_documents',
        ['document_id'],
        ['id'],
        ondelete='CASCADE',
    )


# Undo the change. Documents that were never read have no page count, so they are
# removed first (their pages go with them through the cascade).
def downgrade() -> None:
    """Downgrade schema."""
    op.execute('DELETE FROM case_documents WHERE page_count IS NULL')

    op.drop_constraint(PAGES_FOREIGN_KEY, 'document_pages', type_='foreignkey')
    op.create_foreign_key(
        PAGES_FOREIGN_KEY,
        'document_pages',
        'case_documents',
        ['document_id'],
        ['id'],
    )

    op.alter_column('case_documents', 'page_count', existing_type=sa.Integer(), nullable=False)

    # Dropping a column also drops its check.
    op.drop_column('case_documents', 'status_changed_at')
    op.drop_column('case_documents', 'tries')
    op.drop_column('case_documents', 'processed_at')
    op.drop_column('case_documents', 'error')
    op.drop_column('case_documents', 'status')
