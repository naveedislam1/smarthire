"""candidates: uploaded resumes (file + parsed text/skills)

Revision ID: d2b3_candidate_resumes
Revises: c1a9_add_outbox
Create Date: 2026-12-02 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd2b3_candidate_resumes'
down_revision = 'c1a9_add_outbox'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'candidate_resumes',
        sa.Column('candidate_id', sa.Uuid(), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('content_type', sa.String(length=127), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('text', sa.String(), nullable=False),
        sa.Column(
            'extracted_skills',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column('extracted_experience_years', sa.Integer(), nullable=True),
        sa.Column(
            'uploaded_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['candidate_id'], ['candidates.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('candidate_id'),
    )


def downgrade() -> None:
    op.drop_table('candidate_resumes')
