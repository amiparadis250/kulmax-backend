"""Business rules for `notifications`; the only module other features may call.

Phase 2: the staff dashboard feed (the bell). See docs/specs/notifications.md.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.notifications import repository
from app.features.notifications.models import (
    Channel,
    DeliveryStatus,
    Notification,
    NotificationKind,
)


async def add_feed_entry(
    session: AsyncSession,
    *,
    kind: NotificationKind,
    template: str,
    subject: str,
    message: str,
    order_id: uuid.UUID | None = None,
) -> Notification:
    """A dashboard notification for every staff member (one shared read marker)."""
    now = utcnow()
    entry = Notification(
        kind=kind,
        template=template,
        channel=Channel.DASHBOARD,
        subject=subject,
        message=message,
        order_id=order_id,
        status=DeliveryStatus.SENT,
        attempts=1,
        sent_at=now,
    )
    session.add(entry)
    await session.commit()
    return entry


async def list_feed(
    session: AsyncSession, params: PageParams, *, unread: bool | None = None
) -> tuple[Sequence[Notification], int]:
    return await repository.list_feed(
        session, unread=unread, offset=params.offset, limit=params.limit
    )


async def mark_feed_read(session: AsyncSession, notification_id: uuid.UUID) -> Notification:
    entry = await repository.get_feed_entry(session, notification_id)
    if entry is None:
        raise NotFoundError("Notification not found")
    if entry.read_at is None:
        entry.read_at = utcnow()
        await session.commit()
        await session.refresh(entry)
    return entry


async def mark_order_feed_read(
    session: AsyncSession, order_id: uuid.UUID, *, template: str
) -> None:
    """Reading an order's messages also clears its "new message" bell entries."""
    await repository.mark_order_feed_read(session, order_id, template, utcnow())
    await session.commit()


async def queue_client_email(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    address: str,
    template: str,
    subject: str,
    message: str,
    order_id: uuid.UUID | None = None,
) -> Notification:
    """Queue an email to a client. Sending (email provider + worker) comes in Phase 6; until then
    the row waits in the log as `queued`."""
    entry = Notification(
        kind=NotificationKind.CLIENT_ORDER,
        template=template,
        channel=Channel.EMAIL,
        recipient_client_id=client_id,
        recipient_address=address,
        subject=subject,
        message=message,
        order_id=order_id,
        status=DeliveryStatus.QUEUED,
        attempts=0,
        send_after=utcnow(),
    )
    session.add(entry)
    await session.commit()
    return entry
