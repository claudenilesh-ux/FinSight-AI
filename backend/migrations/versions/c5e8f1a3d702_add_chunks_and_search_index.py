"""add chunks and search index

Revision ID: c5e8f1a3d702
Revises: b7e2d4a91c3f
Create Date: 2026-12-22 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c5e8f1a3d702'
down_revision: Union[str, Sequence[str], None] = 'b7e2d4a91c3f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The size of one embedding vector (nomic-embed-text and the mock both give 768 numbers).
EMBEDDING_DIMENSIONS = 768

# The words a chunk can be found by: the section heading (weight A) counts more than the text (B).
SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english', coalesce(section, '')), 'A') || "
    "setweight(to_tsvector('english', text), 'B')"
)


# Spec 05: documents get a search status, and their pages are cut into chunks
# with an embedding (pgvector) and a full-text index.
def upgrade() -> None:
    """Upgrade schema."""
    # pgvector adds the "vector" column type. Creating it needs a superuser.
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')

    add_search_columns()

    # Old documents start "waiting", and their status last changed at upload,
    # so the first index sweep picks them up.
    op.execute('UPDATE case_documents SET search_status_changed_at = uploaded_at')

    # The chunks' foreign key points at (id, case_id) together, so that pair must be unique.
    op.create_unique_constraint('uq_case_documents_id_case', 'case_documents', ['id', 'case_id'])

    create_chunks_table()


def add_search_columns() -> None:
    op.add_column('case_documents', sa.Column('search_status', sa.String(length=20), server_default='waiting', nullable=False))
    op.add_column('case_documents', sa.Column('search_error', sa.String(length=300), nullable=True))
    op.add_column('case_documents', sa.Column('search_tries', sa.Integer(), server_default='0', nullable=False))
    op.add_column('case_documents', sa.Column('search_status_changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('case_documents', sa.Column('search_model', sa.String(length=100), nullable=True))
    op.add_column('case_documents', sa.Column('chunk_count', sa.Integer(), nullable=True))
    op.add_column('case_documents', sa.Column('indexed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        'ck_case_documents_search_status',
        'case_documents',
        "search_status IN ('waiting', 'indexing', 'indexed', 'failed')",
    )


def create_chunks_table() -> None:
    op.create_table(
        'chunks',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('document_id', sa.Uuid(), nullable=False),
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column('page_number', sa.Integer(), nullable=False),
        sa.Column('chunk_index', sa.Integer(), nullable=False),
        sa.Column('section', sa.String(length=120), nullable=True),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('embedding', Vector(EMBEDDING_DIMENSIONS), nullable=False),
        sa.Column('embedding_model', sa.String(length=100), nullable=False),
        sa.Column(
            'search_vector',
            postgresql.TSVECTOR(),
            sa.Computed(SEARCH_VECTOR_SQL, persisted=True),
            nullable=True,
        ),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('page_number >= 1', name='ck_chunks_page_number'),
        sa.CheckConstraint('chunk_index >= 0', name='ck_chunks_chunk_index'),
        sa.CheckConstraint('char_length(text) BETWEEN 1 AND 1000', name='ck_chunks_text_length'),
        # Deleting a document deletes its chunks in the database itself.
        sa.ForeignKeyConstraint(
            ['document_id', 'case_id'],
            ['case_documents.id', 'case_documents.case_id'],
            name='fk_chunks_document_case',
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('document_id', 'chunk_index', name='uq_chunks_document_index'),
    )
    # Search by meaning: HNSW with cosine distance.
    op.create_index(
        'ix_chunks_embedding_hnsw',
        'chunks',
        ['embedding'],
        postgresql_using='hnsw',
        postgresql_with={'m': 16, 'ef_construction': 64},
        postgresql_ops={'embedding': 'vector_cosine_ops'},
    )
    # Search by keywords.
    op.create_index('ix_chunks_search_vector', 'chunks', ['search_vector'], postgresql_using='gin')
    # Every search reads one case and one model.
    op.create_index('ix_chunks_case_model', 'chunks', ['case_id', 'embedding_model'])


# Undo the change. The extension stays: other database objects may use it,
# and dropping it needs a superuser too.
def downgrade() -> None:
    """Downgrade schema."""
    # Dropping the table also drops its indexes and constraints.
    op.drop_table('chunks')
    op.drop_constraint('uq_case_documents_id_case', 'case_documents', type_='unique')
    # Dropping a column also drops its check.
    op.drop_column('case_documents', 'indexed_at')
    op.drop_column('case_documents', 'chunk_count')
    op.drop_column('case_documents', 'search_model')
    op.drop_column('case_documents', 'search_status_changed_at')
    op.drop_column('case_documents', 'search_tries')
    op.drop_column('case_documents', 'search_error')
    op.drop_column('case_documents', 'search_status')
