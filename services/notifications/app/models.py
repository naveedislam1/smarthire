"""Notifications models (owned by the notifications service).

* ``Notification`` — one per application lifecycle event. ``event_id`` is unique,
  so a redelivered event never creates a second notification (or a second email).
  ``email_status`` tracks the email channel: ``pending`` → ``sent`` (or
  ``no_address`` when no email is known, ``disabled`` when email is off).
* ``Contact`` — read-model of a user's email, fed by ``user.registered`` and
  ``candidate.upserted`` (a candidate's id is their user id).
"""

import uuid
from datetime import datetime

from smarthire_common.models import UUIDMixin
from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

EMAIL_PENDING = "pending"
EMAIL_SENT = "sent"
EMAIL_NO_ADDRESS = "no_address"
EMAIL_DISABLED = "disabled"
# Celery gave up after its retries (the error is logged; a redelivery retries it).
EMAIL_FAILED = "failed"


class Notification(UUIDMixin, Base):
    __tablename__ = "notifications"

    event_id: Mapped[uuid.UUID | None] = mapped_column(unique=True, nullable=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    message: Mapped[str] = mapped_column(String, nullable=False)
    read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    email_status: Mapped[str] = mapped_column(String(16), nullable=False, default=EMAIL_PENDING)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
