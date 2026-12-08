"""DB queries for `orders`. Only `orders.service` may import this module."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import ColumnElement, and_, case, false, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.orders.models import (
    Order,
    OrderReferenceCounter,
    OrderSource,
    OrderStatus,
    ServiceType,
)


@dataclass(frozen=True)
class OrderFilters:
    statuses: Sequence[OrderStatus] = ()
    service_type: ServiceType | None = None
    source: OrderSource | None = None
    client_id: uuid.UUID | None = None
    vehicle_id: uuid.UUID | None = None
    created_from: datetime | None = None  # inclusive, UTC
    created_before: datetime | None = None  # exclusive, UTC
    collection_from: date | None = None
    collection_to: date | None = None
    only_ids: Sequence[uuid.UUID] | None = None  # e.g. orders with unread messages
    exclude_ids: Sequence[uuid.UUID] | None = None
    search: str | None = None
    payment_statuses: Sequence[str] = ()


def payment_status_condition(status: str) -> ColumnElement[bool]:
    """Same rule as `service.payment_of`, in SQL (sales.md "Payment status")."""
    paid, price = Order.amount_paid_rwf, Order.agreed_price_rwf
    if status == "unpaid":
        return paid == 0
    if status == "partly_paid":
        return and_(paid > 0, or_(price.is_(None), paid < price))
    if status == "paid":
        return and_(paid > 0, price.is_not(None), paid == price)
    if status == "overpaid":
        return and_(price.is_not(None), paid > price)
    return false()


def _conditions(f: OrderFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [true()]
    if f.payment_statuses:
        where.append(or_(*(payment_status_condition(s) for s in f.payment_statuses)))
    if f.statuses:
        where.append(Order.status.in_(list(f.statuses)))
    if f.service_type is not None:
        where.append(Order.service_type == f.service_type)
    if f.source is not None:
        where.append(Order.source == f.source)
    if f.client_id is not None:
        where.append(Order.client_id == f.client_id)
    if f.vehicle_id is not None:
        where.append(Order.vehicle_id == f.vehicle_id)
    if f.created_from is not None:
        where.append(Order.created_at >= f.created_from)
    if f.created_before is not None:
        where.append(Order.created_at < f.created_before)
    if f.collection_from is not None:
        where.append(Order.collection_date >= f.collection_from)
    if f.collection_to is not None:
        where.append(Order.collection_date <= f.collection_to)
    if f.only_ids is not None:
        where.append(Order.id.in_(list(f.only_ids)))
    if f.exclude_ids:
        where.append(Order.id.not_in(list(f.exclude_ids)))
    if f.search:
        pattern = f"%{f.search.strip()}%"
        where.append(
            or_(
                Order.reference.ilike(pattern),
                Order.contact_name.ilike(pattern),
                Order.company_name.ilike(pattern),
            )
        )
    return where


async def list_orders(
    session: AsyncSession, filters: OrderFilters, *, offset: int, limit: int
) -> tuple[Sequence[Order], int]:
    where = _conditions(filters)
    total = await session.scalar(select(func.count()).select_from(Order).where(*where))
    result = await session.execute(
        select(Order)
        .where(*where)
        .order_by(Order.created_at.desc(), Order.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def get(session: AsyncSession, order_id: uuid.UUID, *, lock: bool = False) -> Order | None:
    # populate_existing: re-read the row even if the session holds it (server-set timestamps).
    query = select(Order).where(Order.id == order_id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def get_for_client(
    session: AsyncSession, client_id: uuid.UUID, order_id: uuid.UUID, *, lock: bool = False
) -> Order | None:
    """Ownership is part of the query itself (ADR 0006): another client's order is not found."""
    query = (
        select(Order)
        .where(Order.id == order_id, Order.client_id == client_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def next_reference_number(session: AsyncSession, year: int) -> int:
    """Issue the next number for `year`. The row lock lasts until the caller's commit, so
    concurrent creates wait for each other and never share a number."""
    await session.execute(
        insert(OrderReferenceCounter)
        .values(year=year, last_value=0)
        .on_conflict_do_nothing(index_elements=["year"])
    )
    counter = (
        await session.execute(
            select(OrderReferenceCounter)
            .where(OrderReferenceCounter.year == year)
            .with_for_update()
        )
    ).scalar_one()
    counter.last_value += 1
    return counter.last_value


async def status_counts_by_client(
    session: AsyncSession, client_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    rows = await session.execute(
        select(Order.client_id, Order.status, func.count())
        .where(Order.client_id.in_(list(client_ids)))
        .group_by(Order.client_id, Order.status)
    )
    counts: dict[uuid.UUID, dict[str, int]] = {}
    for client_id, status, count in rows.all():
        if client_id is None:
            continue
        counts.setdefault(client_id, {})[status.value] = count
    return counts


async def money_by_client(
    session: AsyncSession, client_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, dict[str, float]]]:
    """Per client and status: sum of agreed prices, paid, and balance still due (never below 0)."""
    due = case(
        (
            Order.agreed_price_rwf > Order.amount_paid_rwf,
            Order.agreed_price_rwf - Order.amount_paid_rwf,
        ),
        else_=0,
    )
    rows = await session.execute(
        select(
            Order.client_id,
            Order.status,
            func.coalesce(func.sum(Order.agreed_price_rwf), 0),
            func.coalesce(func.sum(Order.amount_paid_rwf), 0),
            func.coalesce(func.sum(due), 0),
        )
        .where(Order.client_id.in_(list(client_ids)), Order.agreed_price_rwf.is_not(None))
        .group_by(Order.client_id, Order.status)
    )
    money: dict[uuid.UUID, dict[str, dict[str, float]]] = {}
    for client_id, status, price, paid, balance in rows.all():
        if client_id is None:
            continue
        money.setdefault(client_id, {})[status.value] = {
            "price": float(price),
            "paid": float(paid),
            "due": float(balance),
        }
    return money


async def references_by_ids(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    rows = await session.execute(select(Order.id, Order.reference).where(Order.id.in_(ids)))
    return {order_id: reference for order_id, reference in rows.all()}


async def on_trip_at(session: AsyncSession, vehicle_id: uuid.UUID, at: datetime) -> Order | None:
    """The order whose trip on this truck covers `at`: dispatched at or before it and not yet
    delivered then. The latest dispatch wins."""
    result = await session.execute(
        select(Order)
        .where(
            Order.vehicle_id == vehicle_id,
            Order.dispatched_at.is_not(None),
            Order.dispatched_at <= at,
            or_(Order.delivered_at.is_(None), Order.delivered_at > at),
        )
        .order_by(Order.dispatched_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def dispatched_cold_chain(session: AsyncSession) -> Sequence[Order]:
    """Cold-chain orders on the road now (the no-data check)."""
    result = await session.execute(
        select(Order).where(
            Order.status == OrderStatus.DISPATCHED,
            Order.service_type == ServiceType.COLD_CHAIN,
            Order.vehicle_id.is_not(None),
        )
    )
    return result.scalars().all()


async def carried_by_vehicle(session: AsyncSession, vehicle_id: uuid.UUID) -> Order | None:
    result = await session.execute(
        select(Order)
        .where(Order.vehicle_id == vehicle_id, Order.status == OrderStatus.DISPATCHED)
        .order_by(Order.dispatched_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def counts_by_status(
    session: AsyncSession, open_statuses: Sequence[OrderStatus], since: datetime
) -> dict[OrderStatus, int]:
    """Orders per status: every order in `open_statuses`, the others only if changed since
    `since` (the dashboard: work in progress, plus what was finished today)."""
    result = await session.execute(
        select(Order.status, func.count())
        .where(or_(Order.status.in_(list(open_statuses)), Order.updated_at >= since))
        .group_by(Order.status)
    )
    counts = {status: 0 for status in OrderStatus}
    for status, n in result.all():
        counts[status] = n
    return counts
