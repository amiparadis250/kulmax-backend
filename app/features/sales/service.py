"""Business rules for `sales`; the public interface of the feature. See docs/specs/sales.md.

A sale linked to an order moves that order's paid total in the same transaction
(`orders.service.add_to_paid`), so payment status, balance and the "to collect" lists stay right.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, ConflictError, NotFoundError
from app.core.pagination import PageParams
from app.core.time import business_today, utcnow
from app.features.clients import service as clients_service
from app.features.orders import service as orders_service
from app.features.sales import repository
from app.features.sales.events import SALE_RECORDED, SaleRecorded
from app.features.sales.models import PaymentMethod, Sale, SaleCategory
from app.features.sales.repository import SaleFilters
from app.features.sales.schemas import (
    PaymentClientOut,
    SaleCategoryCreate,
    SaleCategoryRead,
    SaleCategoryUpdate,
    SaleCreate,
    SalePage,
    SaleRead,
    SaleUpdate,
)
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service


def _fields(fields: dict[str, str]) -> BusinessRuleError:
    return BusinessRuleError(
        "Request validation failed", code="validation_error", details={"fields": fields}
    )


def _check_date(sale_date: object) -> None:
    if sale_date is not None and sale_date > business_today():  # type: ignore[operator]
        raise _fields({"sale_date": "The sale date cannot be in the future"})


async def _account_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    from app.features.finance import service as finance_service  # finance imports sales

    return await finance_service.account_names(session, ids)


async def _check_account(
    session: AsyncSession, account_id: uuid.UUID | None, *, keep: uuid.UUID | None = None
) -> None:
    """The money account must exist and be active; `keep` (the sale's current one) may not be."""
    if account_id is None or account_id == keep:
        return
    from app.features.finance import service as finance_service  # finance imports sales

    await finance_service.ensure_account_selectable(session, account_id, field="account_id")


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
    clients = await clients_service.contacts_by_ids(
        session, {s.client_id for s in sales if s.client_id}
    )
    categories = await repository.category_names(
        session, {s.category_id for s in sales if s.category_id}
    )
    accounts = await _account_names(session, {s.account_id for s in sales if s.account_id})

    def client(s: Sale) -> tuple[str | None, str | None]:
        account = clients.get(s.client_id) if s.client_id else None
        return (account.name, account.phone) if account else (s.client_name, s.client_phone)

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
            account_id=s.account_id,
            account_name=accounts.get(s.account_id) if s.account_id else None,
            note=s.note,
            client_id=s.client_id,
            client_name=client(s)[0],
            client_phone=client(s)[1],
            category_id=s.category_id,
            category_name=categories.get(s.category_id) if s.category_id else None,
            estimated_distance_km=float(s.estimated_distance_km)
            if s.estimated_distance_km is not None
            else None,
            recorded_by=s.recorded_by,
            recorded_by_name=names.get(s.recorded_by, "—"),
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


@dataclass(frozen=True)
class _OrderClient:
    """Who an order is for: its client account, or the name and phone typed on the order."""

    client_id: uuid.UUID | None
    name: str
    phone: str


async def _resolve_links(
    session: AsyncSession, order_id: uuid.UUID | None, vehicle_id: uuid.UUID | None
) -> tuple[_OrderClient | None, uuid.UUID | None]:
    """Checks the order can take a payment and the truck exists; returns (the order's client,
    vehicle_id). A one-off sale needs a truck; a payment defaults to the order's truck."""
    order = None
    if order_id is not None:
        found = await orders_service.get_payable_order(session, order_id)
        order = _OrderClient(
            found.client_id, found.company_name or found.contact_name, found.contact_phone
        )
        vehicle_id = vehicle_id or found.vehicle_id
    elif vehicle_id is None:
        raise _fields({"vehicle_id": "Choose the truck"})
    if vehicle_id is not None:
        await vehicles_service.ensure_vehicle_selectable(session, vehicle_id)
    return order, vehicle_id


ClientFields = tuple[uuid.UUID | None, str | None, str | None]


async def _resolve_client(
    session: AsyncSession, order: _OrderClient | None, sent: ClientFields
) -> ClientFields:
    """Who paid: the order's client for a payment (its account, or its name and phone copied);
    for a one-off sale, a client account or a typed name, or nobody."""
    client_id, name, phone = sent
    if order is not None:
        if any(v is not None for v in sent):
            raise BusinessRuleError(
                "A payment for an order is from the order's client",
                code="client_from_order",
                details={"fields": {"client_id": "The client comes from the order"}},
            )
        if order.client_id is not None:
            return order.client_id, None, None
        return None, order.name, order.phone
    if client_id is not None:
        if name is not None:
            raise _fields({"client_name": "Choose a client account or type a name, not both"})
        if not await clients_service.contacts_by_ids(session, {client_id}):
            raise _fields({"client_id": "This client does not exist"})
        return client_id, None, None
    if phone is not None and name is None:
        raise _fields({"client_name": "Add the client's name"})
    return None, name, phone


async def _check_category(
    session: AsyncSession, category_id: uuid.UUID, *, keep: uuid.UUID | None = None
) -> None:
    """A category must exist and be in use; `keep` (the sale's current one) may be inactive."""
    category = await repository.get_category(session, category_id)
    if category is None or (not category.is_active and category_id != keep):
        raise _fields({"category_id": "Choose a category that is in use"})


def _distance(km: float | None) -> Decimal | None:
    return None if km is None else Decimal(str(round(km, 1)))


async def record_sale(session: AsyncSession, user: CurrentUser, data: SaleCreate) -> Sale:
    _check_date(data.sale_date)
    order, vehicle_id = await _resolve_links(session, data.order_id, data.vehicle_id)
    client_id, client_name, client_phone = await _resolve_client(
        session, order, (data.client_id, data.client_name, data.client_phone)
    )
    await _check_category(session, data.category_id)
    await _check_account(session, data.account_id)
    sale = Sale(
        sale_date=data.sale_date,
        order_id=data.order_id,
        client_id=client_id,
        client_name=client_name,
        client_phone=client_phone,
        category_id=data.category_id,
        estimated_distance_km=_distance(data.estimated_distance_km),
        origin=data.origin,
        destination=data.destination,
        vehicle_id=vehicle_id,
        amount=Decimal(str(data.amount)),
        currency="RWF",
        payment_method=data.payment_method,
        payment_reference=data.payment_reference,
        account_id=data.account_id,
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
    client_keys = ("client_id", "client_name", "client_phone")
    if "order_id" in changes or "vehicle_id" in changes or any(k in changes for k in client_keys):
        order, sale.vehicle_id = await _resolve_links(session, new_order, new_vehicle)
        sale.order_id = new_order
        # Client fields sent together replace the client; none sent keeps it (a payment's
        # client is always the order's, so it is worked out again from the order).
        sent: ClientFields = (
            (changes.get("client_id"), changes.get("client_name"), changes.get("client_phone"))
            if order is not None or any(k in changes for k in client_keys)
            else (sale.client_id, sale.client_name, sale.client_phone)
        )
        sale.client_id, sale.client_name, sale.client_phone = await _resolve_client(
            session, order, sent
        )
    if "category_id" in changes:
        if changes["category_id"] is None:
            raise _fields({"category_id": "Choose a category"})
        await _check_category(session, changes["category_id"], keep=sale.category_id)
        sale.category_id = changes["category_id"]
    if "account_id" in changes:
        await _check_account(session, changes["account_id"], keep=sale.account_id)
        sale.account_id = changes["account_id"]
    if "estimated_distance_km" in changes:
        sale.estimated_distance_km = _distance(changes["estimated_distance_km"])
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


# --- categories --------------------------------------------------------------------------------


def _category_read(category: SaleCategory, sales_count: int) -> SaleCategoryRead:
    return SaleCategoryRead(
        id=category.id, name=category.name, is_active=category.is_active, sales_count=sales_count
    )


async def existing_references(session: AsyncSession) -> set[str]:
    """Every payment reference already recorded (imports skip those rows)."""
    return await repository.payment_references(session)


async def list_categories(
    session: AsyncSession, *, include_inactive: bool = False
) -> list[SaleCategoryRead]:
    rows = await repository.list_categories(session, include_inactive=include_inactive)
    return [_category_read(c, n) for c, n in rows]


async def _ensure_name_free(
    session: AsyncSession, name: str, other_than: uuid.UUID | None = None
) -> None:
    if await repository.category_named(session, name, other_than=other_than) is not None:
        raise ConflictError(
            f"There is already a category called “{name}”",
            code="category_exists",
            details={"fields": {"name": "This name is already used"}},
        )


async def create_category(session: AsyncSession, data: SaleCategoryCreate) -> SaleCategoryRead:
    await _ensure_name_free(session, data.name)
    category = SaleCategory(name=data.name, is_active=True)
    session.add(category)
    await session.commit()
    return _category_read(category, 0)


async def update_category(
    session: AsyncSession, category_id: uuid.UUID, data: SaleCategoryUpdate
) -> SaleCategoryRead:
    category = await repository.get_category(session, category_id)
    if category is None:
        raise NotFoundError("Category not found")
    changes = data.model_dump(exclude_unset=True)
    nulls = {k: "Cannot be empty" for k, v in changes.items() if v is None}
    if nulls:
        raise _fields(nulls)
    if "name" in changes:
        await _ensure_name_free(session, changes["name"], other_than=category.id)
        category.name = changes["name"]
    if "is_active" in changes:
        category.is_active = changes["is_active"]
    await session.commit()
    return _category_read(category, await repository.category_sales_count(session, category.id))


# --- money accounts (finance.md) -----------------------------------------------------


async def totals_by_account(
    session: AsyncSession, date_from: date | None = None, date_to: date | None = None
) -> dict[uuid.UUID, Decimal]:
    """Money received into each account (sales with an account), optionally for a period."""
    return await repository.totals_by_account(session, date_from, date_to)


async def unassigned_by_method(session: AsyncSession) -> list[tuple[PaymentMethod, int, Decimal]]:
    """Sales with no account yet, per payment method: (method, count, amount)."""
    return await repository.unassigned_by_method(session)


async def assign_account(
    session: AsyncSession, method: PaymentMethod, account_id: uuid.UUID
) -> tuple[int, Decimal]:
    """Put every sale of `method` that has no account into `account_id`. The caller commits."""
    return await repository.assign_account(session, method, account_id)


@dataclass(frozen=True)
class ReceivedSale:
    """A sale as a line of an account statement."""

    id: uuid.UUID
    sale_date: date
    amount: Decimal
    label: str
    reference: str | None
    created_at: datetime
    recorded_by: uuid.UUID


async def received_into(session: AsyncSession, account_id: uuid.UUID) -> list[ReceivedSale]:
    sales = await repository.received_into(session, account_id)
    refs = await orders_service.references_by_ids(
        session, {s.order_id for s in sales if s.order_id}
    )
    return [
        ReceivedSale(
            id=s.id,
            sale_date=s.sale_date,
            amount=s.amount,
            label=f"Payment for {refs[s.order_id]}"
            if s.order_id and s.order_id in refs
            else f"Sale: {s.origin} → {s.destination}",
            reference=s.payment_reference,
            created_at=s.created_at,
            recorded_by=s.recorded_by,
        )
        for s in sales
    ]


async def has_sales_in(session: AsyncSession, account_id: uuid.UUID) -> bool:
    return await repository.has_sales_in(session, account_id)
