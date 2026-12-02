"""DB queries for `sales`. Only `sales.service` may import this module."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sales.models import PaymentMethod, Sale


@dataclass(frozen=True)
class SaleFilters:
    date_from: date | None = None
    date_to: date | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    payment_method: PaymentMethod | None = None


def _conditions(f: SaleFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if f.date_from is not None:
        where.append(Sale.sale_date >= f.date_from)
    if f.date_to is not None:
        where.append(Sale.sale_date <= f.date_to)
    if f.vehicle_id is not None:
        where.append(Sale.vehicle_id == f.vehicle_id)
    if f.order_id is not None:
        where.append(Sale.order_id == f.order_id)
    if f.payment_method is not None:
        where.append(Sale.payment_method == f.payment_method)
    return where


async def list_sales(
    session: AsyncSession,
    filters: SaleFilters,
    *,
    offset: int,
    limit: int,
    oldest_first: bool = False,
) -> tuple[Sequence[Sale], int, Decimal]:
    where = _conditions(filters)
    total, amount = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Sale.amount), 0))
            .select_from(Sale)
            .where(*where)
        )
    ).one()
    order = (
        (Sale.sale_date, Sale.created_at, Sale.id)
        if oldest_first
        else (Sale.sale_date.desc(), Sale.created_at.desc(), Sale.id)
    )
    result = await session.execute(
        select(Sale).where(*where).order_by(*order).offset(offset).limit(limit)
    )
    return result.scalars().all(), int(total or 0), Decimal(amount or 0)


async def get(session: AsyncSession, sale_id: uuid.UUID, *, lock: bool = False) -> Sale | None:
    query = select(Sale).where(Sale.id == sale_id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()
