"""Notification data access."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Notification


class NotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, notification: Notification) -> Notification:
        self.session.add(notification)
        await self.session.commit()
        await self.session.refresh(notification)
        return notification

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        candidate_id: uuid.UUID | None = None,
    ) -> tuple[list[Notification], int]:
        stmt = select(Notification)
        count_stmt = select(func.count()).select_from(Notification)
        if candidate_id is not None:
            stmt = stmt.where(Notification.candidate_id == candidate_id)
            count_stmt = count_stmt.where(Notification.candidate_id == candidate_id)
        stmt = stmt.order_by(Notification.created_at.desc()).limit(limit).offset(offset)
        items = list((await self.session.scalars(stmt)).all())
        total = (await self.session.scalar(count_stmt)) or 0
        return items, total
