"""jobs: eligibility rules (min experience, mandatory skills)

Revision ID: d3e4_job_eligibility
Revises: c2b9_add_outbox
Create Date: 2026-12-02 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd3e4_job_eligibility'
down_revision = 'c2b9_add_outbox'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('jobs', sa.Column('min_experience_years', sa.Integer(), nullable=True))
    op.add_column(
        'jobs',
        sa.Column(
            'mandatory_skills',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    # Stages were free text before; keep only valid ones, in pipeline order, and
    # fall back to the full pipeline when none are valid.
    op.execute(
        """
        UPDATE jobs SET hiring_stages = COALESCE(
            (SELECT jsonb_agg(s ORDER BY array_position(
                        ARRAY['screening','interview','offer'], s))
               FROM (SELECT DISTINCT lower(value) AS s
                       FROM jsonb_array_elements_text(hiring_stages)) v
              WHERE s IN ('screening','interview','offer')),
            '["screening","interview","offer"]'::jsonb)
        """
    )


def downgrade() -> None:
    op.drop_column('jobs', 'mandatory_skills')
    op.drop_column('jobs', 'min_experience_years')
