"""notifications: event_id dedupe, email delivery status, contacts read-model

Revision ID: b2c3
Revises: a1b2
Create Date: 2026-12-02 00:00:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = 'b2c3'
down_revision: str | None = 'a1b2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('notifications', sa.Column('event_id', sa.Uuid(), nullable=True))
    op.create_unique_constraint('uq_notifications_event_id', 'notifications', ['event_id'])
    op.add_column(
        'notifications',
        sa.Column('subject', sa.String(length=255), nullable=False, server_default=''),
    )
    # Rows that existed before email delivery are treated as delivered in-app only.
    op.add_column(
        'notifications',
        sa.Column(
            'email_status', sa.String(length=16), nullable=False, server_default='disabled'
        ),
    )
    op.add_column(
        'notifications', sa.Column('emailed_at', sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        'contacts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('email', sa.String(length=320), nullable=False),
        sa.Column('full_name', sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('contacts')
    op.drop_column('notifications', 'emailed_at')
    op.drop_column('notifications', 'email_status')
    op.drop_column('notifications', 'subject')
    op.drop_constraint('uq_notifications_event_id', 'notifications', type_='unique')
    op.drop_column('notifications', 'event_id')
