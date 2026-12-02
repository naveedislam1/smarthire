"""analytics: system error facts (dead-lettered events)

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-02 00:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "system_error_facts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("original_topic", sa.String(length=128), nullable=False),
        sa.Column("consumer_group", sa.String(length=128), nullable=False),
        sa.Column("error", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_system_error_facts_consumer_group", "system_error_facts", ["consumer_group"]
    )


def downgrade() -> None:
    op.drop_index("ix_system_error_facts_consumer_group", table_name="system_error_facts")
    op.drop_table("system_error_facts")
