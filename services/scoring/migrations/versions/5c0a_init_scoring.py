"""init scoring read-models, scores, and outbox

Revision ID: 5c0a_init_scoring
Revises:
Create Date: 2026-10-22 10:00:00.000000
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '5c0a_init_scoring'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'candidate_refs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('skills', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'job_refs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('required_skills', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'application_scores',
        sa.Column('application_id', sa.Uuid(), nullable=False),
        sa.Column('job_id', sa.Uuid(), nullable=False),
        sa.Column('candidate_id', sa.Uuid(), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('matched_skills', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('application_id'),
    )
    op.create_index(op.f('ix_application_scores_candidate_id'), 'application_scores', ['candidate_id'], unique=False)
    op.create_index(op.f('ix_application_scores_job_id'), 'application_scores', ['job_id'], unique=False)

    # Transactional outbox (columns match smarthire_common.events.outbox.OutboxEvent).
    op.create_table(
        'outbox_events',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('topic', sa.String(), nullable=False),
        sa.Column('event_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('type', sa.String(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('published', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(op.f('ix_outbox_events_published'), 'outbox_events', ['published'])


def downgrade() -> None:
    op.drop_index(op.f('ix_outbox_events_published'), table_name='outbox_events')
    op.drop_table('outbox_events')
    op.drop_index(op.f('ix_application_scores_job_id'), table_name='application_scores')
    op.drop_index(op.f('ix_application_scores_candidate_id'), table_name='application_scores')
    op.drop_table('application_scores')
    op.drop_table('job_refs')
    op.drop_table('candidate_refs')
