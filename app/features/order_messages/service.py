"""Business rules for order message threads; the public interface of `order_messages`.

See docs/specs/order_messages.md. Ownership and thread state come from `orders.service`.
"""

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events, rate_limit
from app.core.auth import CurrentClient, CurrentUser
from app.core.errors import BusinessRuleError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.clients import service as clients_service
from app.features.order_messages import repository
from app.features.order_messages.events import ORDER_MESSAGE_CREATED, OrderMessageCreated
from app.features.order_messages.models import OrderMessage, SenderType
from app.features.order_messages.schemas import MessageClientOut, MessageOpsOut
from app.features.orders import service as orders_service
from app.features.orders.models import Order
from app.features.users import service as users_service

Side = Literal["client", "staff"]
CLIENT_MESSAGES_PER_MINUTE = (10, timedelta(minutes=1))
STAFF_NAME_FOR_CLIENTS = "Kulmax"


# --- for `orders` ------------------------------------------------------------------------------


async def unread_counts(
    session: AsyncSession, order_ids: Sequence[uuid.UUID], *, side: str
) -> dict[uuid.UUID, int]:
    return await repository.unread_counts(session, order_ids, side)


async def orders_with_unread(session: AsyncSession, *, side: str) -> list[uuid.UUID]:
    return await repository.orders_with_unread(session, side)


# --- views -------------------------------------------------------------------------------------


async def _names(
    session: AsyncSession, order: Order, messages: Sequence[OrderMessage]
) -> tuple[str, dict[uuid.UUID, str]]:
    client_name = order.contact_name
    if order.client_id is not None:
        client_name = (
            await clients_service.get_order_profile(session, order.client_id)
        ).contact_name
    staff = await users_service.names_by_ids(
        session, {m.sender_staff_id for m in messages if m.sender_staff_id is not None}
    )
    return client_name, staff


async def to_ops_out(
    session: AsyncSession, order: Order, messages: Sequence[OrderMessage]
) -> list[MessageOpsOut]:
    client_name, staff = await _names(session, order, messages)
    return [
        MessageOpsOut(
            id=m.id,
            order_id=m.order_id,
            sender_type=m.sender_type.value,
            sender_name=client_name
            if m.sender_type == SenderType.CLIENT
            else staff.get(m.sender_staff_id, "Kulmax")
            if m.sender_staff_id
            else "Kulmax",
            sender_staff_id=m.sender_staff_id,
            sender_client_id=m.sender_client_id,
            body=m.body,
            read_by_client_at=m.read_by_client_at,
            read_by_staff_at=m.read_by_staff_at,
            created_at=m.created_at,
        )
        for m in messages
    ]


async def to_client_out(
    session: AsyncSession, order: Order, messages: Sequence[OrderMessage]
) -> list[MessageClientOut]:
    client_name, _ = await _names(session, order, [])
    return [
        MessageClientOut(
            id=m.id,
            sender_type=m.sender_type.value,
            # Clients see "Kulmax" for every staff message (owner decision 2026-12-02).
            sender_name=client_name
            if m.sender_type == SenderType.CLIENT
            else STAFF_NAME_FOR_CLIENTS,
            body=m.body,
            read=(m.read_by_client_at if m.sender_type == SenderType.STAFF else m.read_by_staff_at)
            is not None,
            created_at=m.created_at,
        )
        for m in messages
    ]


# --- threads -----------------------------------------------------------------------------------


def _check_open(order: Order) -> None:
    if not orders_service.is_thread_open(order):
        raise BusinessRuleError(
            "This order is closed; its messages are read-only", code="thread_closed"
        )


async def _post(session: AsyncSession, order: Order, message: OrderMessage) -> OrderMessage:
    session.add(message)
    await session.commit()
    await session.refresh(message)
    return message


async def _publish(order: Order, message: OrderMessage, sender_name: str) -> None:
    await events.publish(
        ORDER_MESSAGE_CREATED,
        OrderMessageCreated(
            message_id=message.id,
            order_id=order.id,
            reference=order.reference,
            client_id=order.client_id,
            sender_type=message.sender_type.value,
            sender_name=sender_name,
        ),
    )


async def list_thread(
    session: AsyncSession, order: Order, params: PageParams
) -> tuple[Sequence[OrderMessage], int]:
    return await repository.list_for_order(
        session, order.id, offset=params.offset, limit=params.limit
    )


async def post_as_client(
    session: AsyncSession, client: CurrentClient, order_id: uuid.UUID, body: str
) -> tuple[Order, OrderMessage]:
    order = await orders_service.get_client_order(session, client.id, order_id)
    _check_open(order)
    await rate_limit.hit(
        session,
        f"client-message:{client.id}",
        limit=CLIENT_MESSAGES_PER_MINUTE[0],
        window=CLIENT_MESSAGES_PER_MINUTE[1],
    )
    message = await _post(
        session,
        order,
        OrderMessage(
            # App clock, not the transaction's now(): keeps messages in the order they were sent.
            created_at=utcnow(),
            order_id=order.id,
            sender_type=SenderType.CLIENT,
            sender_client_id=client.id,
            body=body,
            read_by_client_at=utcnow(),
        ),
    )
    await _publish(order, message, client.full_name)
    return order, message


async def post_as_staff(
    session: AsyncSession, user: CurrentUser, order_id: uuid.UUID, body: str
) -> tuple[Order, OrderMessage]:
    order = await orders_service.get_order(session, order_id)
    _check_open(order)
    if order.client_id is None:
        raise BusinessRuleError(
            "This order has no client account to message", code="no_client_account"
        )
    message = await _post(
        session,
        order,
        OrderMessage(
            created_at=utcnow(),
            order_id=order.id,
            sender_type=SenderType.STAFF,
            sender_staff_id=user.id,
            body=body,
            read_by_staff_at=utcnow(),
        ),
    )
    await _publish(order, message, user.full_name)
    return order, message


async def mark_read(session: AsyncSession, order: Order, side: Side) -> None:
    """Marks the other side's messages as read by `side` (any staff member marks for all staff)."""
    await repository.mark_read(session, order.id, side, utcnow())
    await session.commit()
    if side == "staff":
        from app.features.notifications import service as notifications_service

        await notifications_service.mark_order_feed_read(
            session, order.id, template="client_message"
        )
