"""Notification model (owned by the notifications service)."""

import uuid
from datetime import datetime

from smarthire_common.models import UUIDMixin
from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Notification(UUIDMixin, Base):
    __tablename__ = "notifications"

    candidate_id: Mapped[uuid.UUID] = mapped_column(
        index=True, nullable=False
    )
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(String, nullable=False)
    read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
