"""DB queries for `sales`. Only `sales.service` may import this module."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sales.models import PaymentMethod, Sale, SaleCategory


@dataclass(frozen=True)
class SaleFilters:
    date_from: date | None = None
    date_to: date | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    payment_method: PaymentMethod | None = None
    category_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None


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
    if f.category_id is not None:
        where.append(Sale.category_id == f.category_id)
    if f.client_id is not None:
        where.append(Sale.client_id == f.client_id)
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


# --- categories --------------------------------------------------------------------------------


async def list_categories(
    session: AsyncSession, *, include_inactive: bool
) -> list[tuple[SaleCategory, int]]:
    """Categories by name, each with how many sales use it."""
    used = (
        select(Sale.category_id, func.count().label("n"))
        .where(Sale.category_id.is_not(None))
        .group_by(Sale.category_id)
        .subquery()
    )
    query = (
        select(SaleCategory, func.coalesce(used.c.n, 0))
        .outerjoin(used, used.c.category_id == SaleCategory.id)
        .order_by(func.lower(SaleCategory.name))
    )
    if not include_inactive:
        query = query.where(SaleCategory.is_active.is_(True))
    return [(c, int(n)) for c, n in (await session.execute(query)).all()]


async def get_category(session: AsyncSession, category_id: uuid.UUID) -> SaleCategory | None:
    return await session.get(SaleCategory, category_id)


async def category_named(
    session: AsyncSession, name: str, *, other_than: uuid.UUID | None = None
) -> SaleCategory | None:
    query = select(SaleCategory).where(func.lower(SaleCategory.name) == name.lower())
    if other_than is not None:
        query = query.where(SaleCategory.id != other_than)
    return (await session.execute(query)).scalar_one_or_none()


async def category_sales_count(session: AsyncSession, category_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(Sale).where(Sale.category_id == category_id)
    return int((await session.execute(query)).scalar_one())


async def category_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(
        select(SaleCategory.id, SaleCategory.name).where(SaleCategory.id.in_(ids))
    )
    return {i: n for i, n in rows.all()}


async def payment_references(session: AsyncSession) -> set[str]:
    result = await session.execute(
        select(Sale.payment_reference).where(Sale.payment_reference.is_not(None))
    )
    return {ref for ref in result.scalars().all() if ref}


# --- money accounts (finance.md) ---------------------------------------------------------------


async def totals_by_account(
    session: AsyncSession, date_from: date | None = None, date_to: date | None = None
) -> dict[uuid.UUID, Decimal]:
    where: list[ColumnElement[bool]] = [Sale.account_id.is_not(None)]
    if date_from is not None:
        where.append(Sale.sale_date >= date_from)
    if date_to is not None:
        where.append(Sale.sale_date <= date_to)
    rows = await session.execute(
        select(Sale.account_id, func.sum(Sale.amount)).where(*where).group_by(Sale.account_id)
    )
    return {a: Decimal(s or 0) for a, s in rows.all() if a is not None}


async def unassigned_by_method(session: AsyncSession) -> list[tuple[PaymentMethod, int, Decimal]]:
    rows = await session.execute(
        select(Sale.payment_method, func.count(), func.sum(Sale.amount))
        .where(Sale.account_id.is_(None))
        .group_by(Sale.payment_method)
        .order_by(Sale.payment_method)
    )
    return [(m, int(n), Decimal(s or 0)) for m, n, s in rows.all()]


async def assign_account(
    session: AsyncSession, method: PaymentMethod, account_id: uuid.UUID
) -> tuple[int, Decimal]:
    where = (Sale.account_id.is_(None), Sale.payment_method == method)
    count, amount = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Sale.amount), 0)).where(*where)
        )
    ).one()
    await session.execute(update(Sale).where(*where).values(account_id=account_id))
    return int(count), Decimal(amount or 0)


async def received_into(session: AsyncSession, account_id: uuid.UUID) -> Sequence[Sale]:
    """Every sale received into this money account (an account statement, finance.md)."""
    rows = await session.execute(select(Sale).where(Sale.account_id == account_id))
    return rows.scalars().all()


async def has_sales_in(session: AsyncSession, account_id: uuid.UUID) -> bool:
    found = await session.execute(select(Sale.id).where(Sale.account_id == account_id).limit(1))
    return found.first() is not None
