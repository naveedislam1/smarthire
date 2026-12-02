"""Notifications API schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class NotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    type: str
    subject: str
    message: str
    read: bool
    email_status: str
    emailed_at: datetime | None = None
    created_at: datetime
