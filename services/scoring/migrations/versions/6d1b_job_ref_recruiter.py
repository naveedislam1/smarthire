"""scoring: remember which recruiter owns each job (recruiter scoping)

Revision ID: 6d1b_job_ref_recruiter
Revises: 5c0a_init_scoring
Create Date: 2026-12-02 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = '6d1b_job_ref_recruiter'
down_revision = '5c0a_init_scoring'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('job_refs', sa.Column('recruiter_id', sa.Uuid(), nullable=True))
    op.create_index('ix_job_refs_recruiter_id', 'job_refs', ['recruiter_id'])


def downgrade() -> None:
    op.drop_index('ix_job_refs_recruiter_id', table_name='job_refs')
    op.drop_column('job_refs', 'recruiter_id')
