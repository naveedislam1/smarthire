"""init AI assistant: read-models, tasks, interactions, outbox

Revision ID: a5e1_init_ai_assistant
Revises:
Create Date: 2026-12-02 00:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a5e1_init_ai_assistant"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "job_docs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("required_skills", JSONB, nullable=False),
        sa.Column("mandatory_skills", JSONB, nullable=False),
        sa.Column("extracted_keywords", JSONB, nullable=False),
        sa.Column("hiring_stages", JSONB, nullable=False),
        sa.Column("min_experience_years", sa.Integer(), nullable=True),
        sa.Column("recruiter_id", sa.Uuid(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_job_docs_recruiter_id", "job_docs", ["recruiter_id"])

    op.create_table(
        "candidate_docs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("full_name", sa.String(255), nullable=True),
        sa.Column("headline", sa.String(255), nullable=True),
        sa.Column("bio", sa.Text(), nullable=True),
        sa.Column("skills", JSONB, nullable=False),
        sa.Column("experience_years", sa.Integer(), nullable=True),
        sa.Column("resume_text", sa.Text(), nullable=True),
        *_timestamps(),
    )

    op.create_table(
        "score_docs",
        sa.Column("application_id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("matched_skills", JSONB, nullable=False),
    )
    op.create_index("ix_score_docs_job_id", "score_docs", ["job_id"])
    op.create_index("ix_score_docs_candidate_id", "score_docs", ["candidate_id"])

    op.create_table(
        "assistant_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("input", JSONB, nullable=False),
        sa.Column("result", JSONB, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("owner_role", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_assistant_tasks_status", "assistant_tasks", ["status"])
    op.create_index("ix_assistant_tasks_owner_id", "assistant_tasks", ["owner_id"])

    op.create_table(
        "assistant_interactions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("candidate_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_assistant_interactions_kind", "assistant_interactions", ["kind"])
    op.create_index("ix_assistant_interactions_user_id", "assistant_interactions", ["user_id"])

    # Transactional outbox (columns match smarthire_common.events.outbox.OutboxEvent).
    op.create_table(
        "outbox_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_events_published", "outbox_events", ["published"])


def downgrade() -> None:
    op.drop_index("ix_outbox_events_published", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_index("ix_assistant_interactions_user_id", table_name="assistant_interactions")
    op.drop_index("ix_assistant_interactions_kind", table_name="assistant_interactions")
    op.drop_table("assistant_interactions")
    op.drop_index("ix_assistant_tasks_owner_id", table_name="assistant_tasks")
    op.drop_index("ix_assistant_tasks_status", table_name="assistant_tasks")
    op.drop_table("assistant_tasks")
    op.drop_index("ix_score_docs_candidate_id", table_name="score_docs")
    op.drop_index("ix_score_docs_job_id", table_name="score_docs")
    op.drop_table("score_docs")
    op.drop_table("candidate_docs")
    op.drop_index("ix_job_docs_recruiter_id", table_name="job_docs")
    op.drop_table("job_docs")
