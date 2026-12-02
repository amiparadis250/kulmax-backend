"""DB queries for `notifications`. Only `notifications.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.notifications.models import Channel, Notification


async def list_feed(
    session: AsyncSession, *, unread: bool | None, offset: int, limit: int
) -> tuple[Sequence[Notification], int]:
    where = [Notification.channel == Channel.DASHBOARD]
    if unread is True:
        where.append(Notification.read_at.is_(None))
    elif unread is False:
        where.append(Notification.read_at.is_not(None))
    total = await session.scalar(select(func.count()).select_from(Notification).where(*where))
    result = await session.execute(
        select(Notification)
        .where(*where)
        .order_by(Notification.created_at.desc(), Notification.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def get_feed_entry(session: AsyncSession, notification_id: uuid.UUID) -> Notification | None:
    result = await session.execute(
        select(Notification).where(
            Notification.id == notification_id, Notification.channel == Channel.DASHBOARD
        )
    )
    return result.scalar_one_or_none()


async def mark_order_feed_read(
    session: AsyncSession, order_id: uuid.UUID, template: str, at: datetime
) -> None:
    await session.execute(
        update(Notification)
        .where(
            Notification.order_id == order_id,
            Notification.template == template,
            Notification.channel == Channel.DASHBOARD,
            Notification.read_at.is_(None),
        )
        .values(read_at=at)
    )
