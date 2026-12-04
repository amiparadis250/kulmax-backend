"""Business rules for `sales`; the public interface of the feature. See docs/specs/sales.md.

A sale linked to an order moves that order's paid total in the same transaction
(`orders.service.add_to_paid`), so payment status, balance and the "to collect" lists stay right.
"""

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, NotFoundError
from app.core.pagination import PageParams
from app.core.time import business_today, utcnow
from app.features.orders import service as orders_service
from app.features.sales import repository
from app.features.sales.events import SALE_RECORDED, SaleRecorded
from app.features.sales.models import PaymentMethod, Sale
from app.features.sales.repository import SaleFilters
from app.features.sales.schemas import PaymentClientOut, SaleCreate, SalePage, SaleRead, SaleUpdate
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service


def _fields(fields: dict[str, str]) -> BusinessRuleError:
    return BusinessRuleError(
        "Request validation failed", code="validation_error", details={"fields": fields}
    )


def _check_date(sale_date: object) -> None:
    if sale_date is not None and sale_date > business_today():  # type: ignore[operator]
        raise _fields({"sale_date": "The sale date cannot be in the future"})


# --- views -------------------------------------------------------------------------------------


async def to_read(session: AsyncSession, sales: Sequence[Sale]) -> list[SaleRead]:
    plates = await vehicles_service.plates_by_ids(
        session, {s.vehicle_id for s in sales if s.vehicle_id}
    )
    refs = await orders_service.references_by_ids(
        session, {s.order_id for s in sales if s.order_id}
    )
    names = await users_service.names_by_ids(
        session,
        {s.recorded_by for s in sales} | {s.edited_by for s in sales if s.edited_by},
    )
    return [
        SaleRead(
            id=s.id,
            sale_date=s.sale_date,
            origin=s.origin,
            destination=s.destination,
            vehicle_id=s.vehicle_id,
            vehicle_plate=plates.get(s.vehicle_id) if s.vehicle_id else None,
            order_id=s.order_id,
            order_reference=refs.get(s.order_id) if s.order_id else None,
            amount=float(s.amount),
            currency="RWF",
            payment_method=s.payment_method,
            payment_reference=s.payment_reference,
            note=s.note,
            recorded_by=s.recorded_by,
            recorded_by_name=names.get(s.recorded_by, "â€”"),
            edited_at=s.edited_at,
            edited_by_name=names.get(s.edited_by) if s.edited_by else None,
            created_at=s.created_at,
        )
        for s in sales
    ]


def to_client(sales: Sequence[Sale]) -> list[PaymentClientOut]:
    return [
        PaymentClientOut(
            id=s.id,
            sale_date=s.sale_date,
            amount=float(s.amount),
            payment_method=s.payment_method,
            payment_reference=s.payment_reference,
        )
        for s in sales
    ]


# --- reading -----------------------------------------------------------------------------------


async def get_sale(session: AsyncSession, sale_id: uuid.UUID) -> Sale:
    sale = await repository.get(session, sale_id)
    if sale is None:
        raise NotFoundError("Sale not found")
    return sale


async def list_sales(session: AsyncSession, params: PageParams, filters: SaleFilters) -> SalePage:
    sales, total, amount = await repository.list_sales(
        session, filters, offset=params.offset, limit=params.limit
    )
    return SalePage(
        items=await to_read(session, sales),
        total=total,
        page=params.page,
        limit=params.limit,
        total_amount=float(amount),
    )


async def list_for_order(
    session: AsyncSession, order_id: uuid.UUID, params: PageParams
) -> tuple[Sequence[Sale], int]:
    """An order's payments, oldest first (the order's Payment card, and the client's view)."""
    sales, total, _ = await repository.list_sales(
        session,
        SaleFilters(order_id=order_id),
        offset=params.offset,
        limit=params.limit,
        oldest_first=True,
    )
    return sales, total


# --- writing -----------------------------------------------------------------------------------


async def _resolve_links(
    session: AsyncSession, order_id: uuid.UUID | None, vehicle_id: uuid.UUID | None
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Checks the order can take a payment and the truck exists; returns (client_id, vehicle_id).
    A one-off sale needs a truck; a payment for an order defaults to the order's truck."""
    client_id = None
    if order_id is not None:
        order = await orders_service.get_payable_order(session, order_id)
        client_id = order.client_id
        vehicle_id = vehicle_id or order.vehicle_id
    elif vehicle_id is None:
        raise _fields({"vehicle_id": "Choose the truck"})
    if vehicle_id is not None:
        await vehicles_service.ensure_vehicle_selectable(session, vehicle_id)
    return client_id, vehicle_id


async def record_sale(session: AsyncSession, user: CurrentUser, data: SaleCreate) -> Sale:
    _check_date(data.sale_date)
    client_id, vehicle_id = await _resolve_links(session, data.order_id, data.vehicle_id)
    sale = Sale(
        sale_date=data.sale_date,
        order_id=data.order_id,
        client_id=client_id,
        origin=data.origin,
        destination=data.destination,
        vehicle_id=vehicle_id,
        amount=Decimal(str(data.amount)),
        currency="RWF",
        payment_method=data.payment_method,
        payment_reference=data.payment_reference,
        note=data.note,
        recorded_by=user.id,
    )
    session.add(sale)
    if sale.order_id is not None:
        await orders_service.add_to_paid(session, sale.order_id, sale.amount)
    await session.commit()
    await events.publish(
        SALE_RECORDED,
        SaleRecorded(
            sale_id=sale.id,
            order_id=sale.order_id,
            client_id=sale.client_id,
            amount=float(sale.amount),
            sale_date=sale.sale_date,
            payment_method=sale.payment_method.value,
        ),
    )
    return await get_sale(session, sale.id)


async def update_sale(
    session: AsyncSession, user: CurrentUser, sale_id: uuid.UUID, data: SaleUpdate
) -> Sale:
    """Correct a wrong sale. Moving the amount or the order keeps both orders' totals right."""
    sale = await repository.get(session, sale_id, lock=True)
    if sale is None:
        raise NotFoundError("Sale not found")
    changes = data.model_dump(exclude_unset=True)
    required = ("sale_date", "origin", "destination", "amount", "payment_method")
    nulls = {k: "Cannot be empty" for k in required if k in changes and changes[k] is None}
    if nulls:
        raise _fields(nulls)
    _check_date(changes.get("sale_date"))

    old_order, old_amount = sale.order_id, sale.amount
    new_order = changes.get("order_id", sale.order_id)
    new_vehicle = changes.get("vehicle_id", sale.vehicle_id)
    if "order_id" in changes or "vehicle_id" in changes:
        sale.client_id, sale.vehicle_id = await _resolve_links(session, new_order, new_vehicle)
        sale.order_id = new_order
    for name in (
        "sale_date",
        "origin",
        "destination",
        "payment_method",
        "payment_reference",
        "note",
    ):
        if name in changes:
            setattr(sale, name, changes[name])
    if "amount" in changes:
        sale.amount = Decimal(str(changes["amount"]))

    if old_order is not None:
        await orders_service.add_to_paid(session, old_order, -old_amount)
    if sale.order_id is not None:
        await orders_service.add_to_paid(session, sale.order_id, sale.amount)
    sale.edited_by = user.id
    sale.edited_at = utcnow()
    await session.commit()
    return await get_sale(session, sale.id)


async def sales_between(
    session: AsyncSession,
    *,
    date_from: date,
    date_to: date,
    vehicle_id: uuid.UUID | None = None,
    payment_method: PaymentMethod | None = None,
    limit: int = 10_000,
) -> list[SaleRead]:
    """Every sale dated in [date_from, date_to], newest first (reports.md)."""
    sales, _, _ = await repository.list_sales(
        session,
        SaleFilters(
            date_from=date_from,
            date_to=date_to,
            vehicle_id=vehicle_id,
            payment_method=payment_method,
        ),
        offset=0,
        limit=limit,
    )
    return await to_read(session, sales)
