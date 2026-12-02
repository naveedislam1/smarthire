"""applications: remember which recruiter owns each job (recruiter scoping)

Revision ID: e5f6_job_ref_recruiter
Revises: d4e5_pipeline_notes_interviews
Create Date: 2026-12-02 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'e5f6_job_ref_recruiter'
down_revision = 'd4e5_pipeline_notes_interviews'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('job_refs', sa.Column('recruiter_id', sa.Uuid(), nullable=True))
    op.create_index('ix_job_refs_recruiter_id', 'job_refs', ['recruiter_id'])


def downgrade() -> None:
    op.drop_index('ix_job_refs_recruiter_id', table_name='job_refs')
    op.drop_column('job_refs', 'recruiter_id')
