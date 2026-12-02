"""applications: job pipeline/eligibility read-models, notes, interviews

Revision ID: d4e5_pipeline_notes_interviews
Revises: c3c9_add_outbox
Create Date: 2026-12-02 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd4e5_pipeline_notes_interviews'
down_revision = 'c3c9_add_outbox'
branch_labels = None
depends_on = None

_JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column('job_refs', sa.Column('title', sa.String(length=255), nullable=True))
    op.add_column(
        'job_refs',
        sa.Column(
            'hiring_stages', _JSONB, nullable=False,
            server_default=sa.text('\'["screening","interview","offer"]\'::jsonb'),
        ),
    )
    op.add_column('job_refs', sa.Column('min_experience_years', sa.Integer(), nullable=True))
    op.add_column(
        'job_refs',
        sa.Column('mandatory_skills', _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        'candidate_refs',
        sa.Column('skills', _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column('candidate_refs', sa.Column('experience_years', sa.Integer(), nullable=True))

    op.create_table(
        'application_notes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('application_id', sa.Uuid(), nullable=False),
        sa.Column('author_id', sa.Uuid(), nullable=False),
        sa.Column('body', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['application_id'], ['applications.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_application_notes_application_id', 'application_notes', ['application_id'])

    interview_status = postgresql.ENUM(
        'SCHEDULED', 'COMPLETED', 'CANCELLED', 'NO_SHOW', name='interview_status'
    )
    interview_status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        'interviews',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('application_id', sa.Uuid(), nullable=False),
        sa.Column('round', sa.Integer(), nullable=False),
        sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('interviewer', sa.String(length=255), nullable=True),
        sa.Column('location', sa.String(length=255), nullable=True),
        sa.Column(
            'status',
            postgresql.ENUM(name='interview_status', create_type=False),
            nullable=False,
        ),
        sa.Column('feedback', sa.String(), nullable=True),
        sa.Column('rating', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['application_id'], ['applications.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_interviews_application_id', 'interviews', ['application_id'])


def downgrade() -> None:
    op.drop_index('ix_interviews_application_id', table_name='interviews')
    op.drop_table('interviews')
    sa.Enum(name='interview_status').drop(op.get_bind(), checkfirst=True)
    op.drop_index('ix_application_notes_application_id', table_name='application_notes')
    op.drop_table('application_notes')
    op.drop_column('candidate_refs', 'experience_years')
    op.drop_column('candidate_refs', 'skills')
    op.drop_column('job_refs', 'mandatory_skills')
    op.drop_column('job_refs', 'min_experience_years')
    op.drop_column('job_refs', 'hiring_stages')
    op.drop_column('job_refs', 'title')
