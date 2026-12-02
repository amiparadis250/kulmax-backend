"""DB queries for `order_messages`. Only `order_messages.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.order_messages.models import OrderMessage, SenderType


def _unread_condition(side: str) -> ColumnElement[bool]:
    """Unread for `side`: messages from the other side not yet read by this side."""
    if side == "client":
        return (OrderMessage.sender_type == SenderType.STAFF) & OrderMessage.read_by_client_at.is_(
            None
        )
    return (OrderMessage.sender_type == SenderType.CLIENT) & OrderMessage.read_by_staff_at.is_(None)


async def list_for_order(
    session: AsyncSession, order_id: uuid.UUID, *, offset: int, limit: int
) -> tuple[Sequence[OrderMessage], int]:
    where = OrderMessage.order_id == order_id
    total = await session.scalar(select(func.count()).select_from(OrderMessage).where(where))
    result = await session.execute(
        select(OrderMessage)
        .where(where)
        .order_by(OrderMessage.created_at, OrderMessage.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def unread_counts(
    session: AsyncSession, order_ids: Sequence[uuid.UUID], side: str
) -> dict[uuid.UUID, int]:
    if not order_ids:
        return {}
    rows = await session.execute(
        select(OrderMessage.order_id, func.count())
        .where(OrderMessage.order_id.in_(list(order_ids)), _unread_condition(side))
        .group_by(OrderMessage.order_id)
    )
    return {order_id: count for order_id, count in rows.all()}


async def orders_with_unread(session: AsyncSession, side: str) -> list[uuid.UUID]:
    rows = await session.execute(
        select(OrderMessage.order_id).where(_unread_condition(side)).distinct()
    )
    return list(rows.scalars().all())


async def mark_read(session: AsyncSession, order_id: uuid.UUID, side: str, at: datetime) -> None:
    column = "read_by_client_at" if side == "client" else "read_by_staff_at"
    await session.execute(
        update(OrderMessage)
        .where(OrderMessage.order_id == order_id, _unread_condition(side))
        .values({column: at})
    )
