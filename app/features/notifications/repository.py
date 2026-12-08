"""DB queries for `notifications`. Only `notifications.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.notifications.models import (
    Channel,
    DeliveryStatus,
    Notification,
    NotificationKind,
    NotificationSettings,
)


async def list_feed(
    session: AsyncSession,
    *,
    unread: bool | None,
    offset: int,
    limit: int,
    hide_kinds: Sequence[NotificationKind] = (),
) -> tuple[Sequence[Notification], int]:
    where = [Notification.channel == Channel.DASHBOARD]
    if hide_kinds:
        where.append(Notification.kind.not_in(list(hide_kinds)))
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


async def settings(session: AsyncSession) -> NotificationSettings:
    """The one settings row, created with the defaults the first time."""
    row = (
        (
            await session.execute(
                select(NotificationSettings).order_by(NotificationSettings.created_at)
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        row = NotificationSettings()
        session.add(row)
        await session.flush()
    return row


async def next_due_whatsapp(session: AsyncSession, now: datetime) -> Notification | None:
    """The oldest queued WhatsApp message that is due, locked for sending."""
    result = await session.execute(
        select(Notification)
        .where(
            Notification.channel == Channel.WHATSAPP,
            Notification.status == DeliveryStatus.QUEUED,
            Notification.send_after <= now,
        )
        .order_by(Notification.send_after, Notification.created_at, Notification.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    return result.scalar_one_or_none()


async def due_emails(session: AsyncSession, now: datetime, limit: int) -> Sequence[Notification]:
    """Queued emails that are due, oldest first, locked for sending."""
    result = await session.execute(
        select(Notification)
        .where(
            Notification.channel == Channel.EMAIL,
            Notification.status == DeliveryStatus.QUEUED,
            Notification.send_after <= now,
        )
        .order_by(Notification.send_after, Notification.created_at, Notification.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return result.scalars().all()


async def last_whatsapp_sent_at(session: AsyncSession) -> datetime | None:
    return await session.scalar(
        select(func.max(Notification.sent_at)).where(Notification.channel == Channel.WHATSAPP)
    )


async def reminder_rounds(session: AsyncSession, incident_id: uuid.UUID) -> int:
    """How many reminder rounds an incident has had (one round = one message per recipient)."""
    count = await session.scalar(
        select(func.count(func.distinct(Notification.group_key))).where(
            Notification.incident_id == incident_id,
            Notification.kind == NotificationKind.REMINDER,
        )
    )
    return count or 0


async def list_log(
    session: AsyncSession,
    *,
    channel: Channel | None,
    status: DeliveryStatus | None,
    incident_id: uuid.UUID | None,
    offset: int,
    limit: int,
) -> tuple[Sequence[Notification], int]:
    where = []
    if channel is not None:
        where.append(Notification.channel == channel)
    if status is not None:
        where.append(Notification.status == status)
    if incident_id is not None:
        where.append(Notification.incident_id == incident_id)
    total = await session.scalar(select(func.count()).select_from(Notification).where(*where))
    result = await session.execute(
        select(Notification)
        .where(*where)
        .order_by(Notification.created_at.desc(), Notification.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0
