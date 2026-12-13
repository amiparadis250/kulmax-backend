"""Business rules for `orders`; the only module other features may call.

Services own the transaction: writes commit before returning; events are published after the
commit. See docs/specs/orders.md (Phase 2: no dispatch / delivery yet).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.auth import CurrentClient, CurrentUser
from app.core.errors import AppError, BusinessRuleError, NotFoundError, PermissionDeniedError
from app.core.pagination import PageParams
from app.core.roles import MANAGERS
from app.core.time import business_day_start_utc, business_today, utcnow
from app.features.clients import service as clients_service
from app.features.orders import repository
from app.features.orders.events import (
    ORDER_CREATED,
    ORDER_STATUS_CHANGED,
    Actor,
    OrderCreated,
    OrderStatusChanged,
)
from app.features.orders.models import Order, OrderLine, OrderSource, OrderStatus, ServiceType
from app.features.orders.repository import OrderFilters
from app.features.orders.schemas import (
    ClientOrderStats,
    LineIn,
    LineOut,
    OrderCancelIn,
    OrderClientCreate,
    OrderClientListOut,
    OrderClientOut,
    OrderClientSummary,
    OrderClientUpdate,
    OrderOpsCreate,
    OrderOpsListOut,
    OrderOpsOut,
    OrderOpsUpdate,
    OrderStatusChange,
    PaymentStatus,
)
from app.features.vehicles import service as vehicles_service
from app.features.vehicles.models import VehicleType

# Status flow (orders.md). Dispatch and delivery came forward to Phase 4 (owner, 2026-12-02).
ALLOWED: dict[OrderStatus, tuple[OrderStatus, ...]] = {
    OrderStatus.PENDING: (OrderStatus.CONFIRMED, OrderStatus.REJECTED, OrderStatus.CANCELLED),
    OrderStatus.CONFIRMED: (OrderStatus.DISPATCHED, OrderStatus.CANCELLED),
    OrderStatus.DISPATCHED: (OrderStatus.DELIVERED,),
    OrderStatus.DELIVERED: (),
    OrderStatus.REJECTED: (),
    OrderStatus.CANCELLED: (),
}
CLOSED = (OrderStatus.REJECTED, OrderStatus.CANCELLED)
STAFF_EDITABLE = (OrderStatus.PENDING, OrderStatus.CONFIRMED)
PRICE_VISIBLE_TO_CLIENT = (OrderStatus.CONFIRMED, OrderStatus.DISPATCHED, OrderStatus.DELIVERED)
TRUCK_VISIBLE_TO_CLIENT = (OrderStatus.DISPATCHED, OrderStatus.DELIVERED)


# --- small helpers -----------------------------------------------------------------------------


def _field_errors(fields: dict[str, str]) -> AppError:
    """Same shape the staff app reads for form errors (`details.fields`)."""
    return BusinessRuleError(
        "Request validation failed", code="validation_error", details={"fields": fields}
    )


def _not_found() -> NotFoundError:
    return NotFoundError("Order not found")


def _check_not_past(**dates: date | None) -> None:
    today = business_today()
    past = {name: "Choose today or a later date" for name, d in dates.items() if d and d < today}
    if past:
        raise BusinessRuleError(
            "A date cannot be in the past", code="date_in_past", details={"fields": past}
        )


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _apply_limits(order: Order, min_c: float | None, max_c: float | None) -> None:
    """Order temperature limits: required for cold chain, cleared for other goods."""
    if order.service_type == ServiceType.OTHER:
        order.min_temp_c = order.max_temp_c = None
        return
    errors: dict[str, str] = {}
    if min_c is None:
        errors["min_temp_c"] = "Cold-chain orders need the lowest temperature (°C)"
    if max_c is None:
        errors["max_temp_c"] = "Cold-chain orders need the highest temperature (°C)"
    if min_c is not None and max_c is not None and min_c >= max_c:
        errors["max_temp_c"] = "Must be above the minimum"
    if errors:
        raise _field_errors(errors)
    order.min_temp_c, order.max_temp_c = _decimal(min_c), _decimal(max_c)


def _set_lines(order: Order, lines: Sequence[LineIn]) -> None:
    order.lines = [
        OrderLine(position=i, description=line.description, quantity=line.quantity)
        for i, line in enumerate(lines, start=1)
    ]


def goods_summary(order: Order) -> str:
    if not order.lines:
        return ""
    first, more = order.lines[0], len(order.lines) - 1
    return f"{first.description} ({first.quantity})" + (f" +{more} more" if more else "")


@dataclass(frozen=True)
class Payment:
    amount_paid_rwf: float
    balance_rwf: float | None
    payment_status: PaymentStatus


def payment_of(order: Order) -> Payment:
    """Paid, balance and status from the order's sales (sales.md "Payment status").
    Same rule as `repository.payment_status_condition`."""
    price = _float(order.agreed_price_rwf)
    paid = float(order.amount_paid_rwf or 0)
    status: PaymentStatus
    if paid <= 0:
        status = "unpaid"
    elif price is None or paid < price:
        status = "partly_paid"
    elif paid == price:
        status = "paid"
    else:
        status = "overpaid"
    return Payment(
        amount_paid_rwf=paid,
        balance_rwf=None if price is None else price - paid,
        payment_status=status,
    )


async def _unread(
    session: AsyncSession, order_ids: list[uuid.UUID], side: str
) -> dict[uuid.UUID, int]:
    # Imported here: order_messages depends on this module for ownership checks.
    from app.features.order_messages import service as messages_service

    return await messages_service.unread_counts(session, order_ids, side=side)


async def _publish_status(
    order: Order, old: OrderStatus, actor: Actor, actor_id: uuid.UUID, reason: str | None
) -> None:
    await events.publish(
        ORDER_STATUS_CHANGED,
        OrderStatusChanged(
            order_id=order.id,
            reference=order.reference,
            client_id=order.client_id,
            contact_name=order.contact_name,
            company_name=order.company_name,
            old_status=old.value,
            new_status=order.status.value,
            actor_type=actor,
            actor_id=actor_id,
            reason=reason,
        ),
    )


# --- views -------------------------------------------------------------------------------------


def _ops_list_fields(order: Order, unread: int, plate: str | None = None) -> dict[str, Any]:
    pay = payment_of(order)
    return {
        "id": order.id,
        "reference": order.reference,
        "status": order.status,
        "source": order.source,
        "service_type": order.service_type,
        "client_id": order.client_id,
        "contact_name": order.contact_name,
        "company_name": order.company_name,
        "contact_phone": order.contact_phone,
        "pickup_location": order.pickup_location,
        "destination": order.destination,
        "requested_collection_date": order.requested_collection_date,
        "collection_date": order.collection_date,
        "vehicle_id": order.vehicle_id,
        "vehicle_plate": plate,
        "driver_name": order.driver_name,
        "driver_phone": order.driver_phone,
        "min_temp_c": _float(order.min_temp_c),
        "max_temp_c": _float(order.max_temp_c),
        "unread_messages": unread,
        "goods_summary": goods_summary(order),
        "agreed_price_rwf": _float(order.agreed_price_rwf),
        "amount_paid_rwf": pay.amount_paid_rwf,
        "balance_rwf": pay.balance_rwf,
        "payment_status": pay.payment_status,
        "delivered_at": order.delivered_at,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
    }


async def _plates(session: AsyncSession, orders: Sequence[Order]) -> dict[uuid.UUID, str]:
    return await vehicles_service.plates_by_ids(
        session, {o.vehicle_id for o in orders if o.vehicle_id is not None}
    )


def _plate(plates: dict[uuid.UUID, str], order: Order) -> str | None:
    return plates.get(order.vehicle_id) if order.vehicle_id else None


async def to_ops_list(session: AsyncSession, orders: Sequence[Order]) -> list[OrderOpsListOut]:
    unread = await _unread(session, [o.id for o in orders], "staff")
    plates = await _plates(session, orders)
    return [
        OrderOpsListOut(**_ops_list_fields(o, unread.get(o.id, 0), _plate(plates, o)))
        for o in orders
    ]


async def to_ops_out(session: AsyncSession, order: Order) -> OrderOpsOut:
    unread = await _unread(session, [order.id], "staff")
    client = None
    if order.client_id is not None:
        p = await clients_service.get_order_profile(session, order.client_id)
        client = OrderClientSummary(
            id=p.client_id,
            type="business" if p.client_type == "business" else "individual",
            full_name=p.contact_name,
            company_name=p.company_name,
            email=p.email,
            phone=p.phone,
        )
    plate = _plate(await _plates(session, [order]), order)
    return OrderOpsOut(
        **_ops_list_fields(order, unread.get(order.id, 0), plate),
        client_notes=order.client_notes,
        internal_notes=order.internal_notes,
        lines=[LineOut.model_validate(line) for line in order.lines],
        rejection_reason=order.rejection_reason,
        cancellation_reason=order.cancellation_reason,
        confirmed_at=order.confirmed_at,
        dispatched_at=order.dispatched_at,
        rejected_at=order.rejected_at,
        cancelled_at=order.cancelled_at,
        received_by_name=order.received_by_name,
        created_by_staff_id=order.created_by_staff_id,
        client=client,
    )


def _client_list_fields(order: Order, unread: int) -> dict[str, Any]:
    return {
        "id": order.id,
        "reference": order.reference,
        "status": order.status,
        "service_type": order.service_type,
        "pickup_location": order.pickup_location,
        "destination": order.destination,
        "requested_collection_date": order.requested_collection_date,
        "collection_date": order.collection_date,
        "goods_summary": goods_summary(order),
        # Price: shown once confirmed (never while pending or after a rejection).
        "agreed_price_rwf": (
            _float(order.agreed_price_rwf)
            if order.status in PRICE_VISIBLE_TO_CLIENT
            or (order.status == OrderStatus.CANCELLED and order.confirmed_at is not None)
            else None
        ),
        "unread_messages": unread,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        **_client_payment(order),
    }


def _client_payment(order: Order) -> dict[str, Any]:
    """Clients see what they paid and still owe once there is an agreed price they can see."""
    visible = order.status in PRICE_VISIBLE_TO_CLIENT or (
        order.status == OrderStatus.CANCELLED and order.confirmed_at is not None
    )
    if not visible:
        return {"amount_paid_rwf": None, "balance_rwf": None, "payment_status": None}
    pay = payment_of(order)
    return {
        "amount_paid_rwf": pay.amount_paid_rwf,
        "balance_rwf": pay.balance_rwf,
        "payment_status": pay.payment_status,
    }


async def to_client_list(
    session: AsyncSession, orders: Sequence[Order]
) -> list[OrderClientListOut]:
    unread = await _unread(session, [o.id for o in orders], "client")
    return [OrderClientListOut(**_client_list_fields(o, unread.get(o.id, 0))) for o in orders]


async def to_client_out(session: AsyncSession, order: Order) -> OrderClientOut:
    unread = await _unread(session, [order.id], "client")
    truck = order.status in TRUCK_VISIBLE_TO_CLIENT
    return OrderClientOut(
        **_client_list_fields(order, unread.get(order.id, 0)),
        contact_name=order.contact_name,
        company_name=order.company_name,
        contact_phone=order.contact_phone,
        client_notes=order.client_notes,
        min_temp_c=_float(order.min_temp_c),
        max_temp_c=_float(order.max_temp_c),
        lines=[LineOut.model_validate(line) for line in order.lines],
        rejection_reason=order.rejection_reason,
        cancellation_reason=order.cancellation_reason,
        confirmed_at=order.confirmed_at,
        dispatched_at=order.dispatched_at,
        delivered_at=order.delivered_at,
        rejected_at=order.rejected_at,
        cancelled_at=order.cancelled_at,
        vehicle_plate=_plate(await _plates(session, [order]), order) if truck else None,
        driver_name=order.driver_name if truck else None,
        driver_phone=order.driver_phone if truck else None,
    )


# --- reading -----------------------------------------------------------------------------------


async def get_order(session: AsyncSession, order_id: uuid.UUID) -> Order:
    order = await repository.get(session, order_id)
    if order is None:
        raise _not_found()
    return order


async def get_client_order(
    session: AsyncSession, client_id: uuid.UUID, order_id: uuid.UUID
) -> Order:
    """The client's own order, or 404 (also used by `order_messages`)."""
    order = await repository.get_for_client(session, client_id, order_id)
    if order is None:
        raise _not_found()
    return order


def is_thread_open(order: Order) -> bool:
    return order.status not in CLOSED


@dataclass(frozen=True)
class OpsListQuery:
    statuses: Sequence[OrderStatus] = ()
    service_type: ServiceType | None = None
    source: OrderSource | None = None
    client_id: uuid.UUID | None = None
    vehicle_id: uuid.UUID | None = None
    created_from: date | None = None
    created_to: date | None = None
    collection_from: date | None = None
    collection_to: date | None = None
    has_unread: bool | None = None
    payment_statuses: Sequence[str] = ()
    search: str | None = None


def _created_range(start: date | None, end: date | None) -> dict[str, Any]:
    return {
        "created_from": business_day_start_utc(start) if start else None,
        "created_before": business_day_start_utc(end + timedelta(days=1)) if end else None,
    }


async def list_ops_orders(
    session: AsyncSession, params: PageParams, q: OpsListQuery
) -> tuple[Sequence[Order], int]:
    only_ids = exclude_ids = None
    if q.has_unread is not None:
        from app.features.order_messages import service as messages_service

        unread_ids = await messages_service.orders_with_unread(session, side="staff")
        if q.has_unread:
            only_ids = unread_ids
        else:
            exclude_ids = unread_ids
    filters = OrderFilters(
        statuses=q.statuses,
        service_type=q.service_type,
        source=q.source,
        client_id=q.client_id,
        vehicle_id=q.vehicle_id,
        collection_from=q.collection_from,
        collection_to=q.collection_to,
        only_ids=only_ids,
        exclude_ids=exclude_ids,
        search=q.search,
        payment_statuses=q.payment_statuses,
        **_created_range(q.created_from, q.created_to),
    )
    return await repository.list_orders(session, filters, offset=params.offset, limit=params.limit)


async def list_client_orders(
    session: AsyncSession,
    client_id: uuid.UUID,
    params: PageParams,
    *,
    statuses: Sequence[OrderStatus] = (),
    created_from: date | None = None,
    created_to: date | None = None,
) -> tuple[Sequence[Order], int]:
    filters = OrderFilters(
        statuses=statuses, client_id=client_id, **_created_range(created_from, created_to)
    )
    return await repository.list_orders(session, filters, offset=params.offset, limit=params.limit)


# --- creating ----------------------------------------------------------------------------------


async def _reference(session: AsyncSession) -> str:
    year = business_today().year
    number = await repository.next_reference_number(session, year)
    return f"ORD-{year}-{number:04d}"


async def create_client_order(
    session: AsyncSession, client: CurrentClient, data: OrderClientCreate
) -> Order:
    if not client.email_verified:
        raise PermissionDeniedError(
            "Please confirm your email address before requesting a shipment",
            code="email_not_verified",
        )
    _check_not_past(requested_collection_date=data.requested_collection_date)
    profile = await clients_service.get_order_profile(session, client.id)
    order = Order(
        source=OrderSource.CLIENT_PORTAL,
        client_id=client.id,
        contact_name=data.contact_name or profile.contact_name,
        company_name=data.company_name
        if "company_name" in data.model_fields_set
        else profile.company_name,
        contact_phone=data.contact_phone or profile.phone,
        service_type=data.service_type,
        pickup_location=data.pickup_location,
        destination=data.destination,
        requested_collection_date=data.requested_collection_date,
        client_notes=data.client_notes,
        status=OrderStatus.PENDING,
    )
    _apply_limits(order, data.min_temp_c, data.max_temp_c)
    _set_lines(order, data.lines)
    order.reference = await _reference(session)
    session.add(order)
    await session.commit()
    await _publish_created(order, "client", client.id)
    return await get_order(session, order.id)


async def create_ops_order(session: AsyncSession, user: CurrentUser, data: OrderOpsCreate) -> Order:
    _check_not_past(requested_collection_date=data.requested_collection_date)
    if data.client_id is not None:
        profile = await clients_service.get_order_profile(session, data.client_id)
        contact_name = data.contact_name or profile.contact_name
        company_name = (
            data.company_name if "company_name" in data.model_fields_set else profile.company_name
        )
        contact_phone = data.contact_phone or profile.phone
    else:
        missing = {
            name: "Field required"
            for name in ("contact_name", "contact_phone")
            if not getattr(data, name)
        }
        if missing:
            raise _field_errors(missing)
        contact_name, company_name = data.contact_name or "", data.company_name
        contact_phone = data.contact_phone or ""
    order = Order(
        source=OrderSource.STAFF,
        client_id=data.client_id,
        created_by_staff_id=user.id,
        contact_name=contact_name,
        company_name=company_name,
        contact_phone=contact_phone,
        service_type=data.service_type,
        pickup_location=data.pickup_location,
        destination=data.destination,
        requested_collection_date=data.requested_collection_date,
        client_notes=data.client_notes,
        internal_notes=data.internal_notes,
        status=OrderStatus.PENDING,
    )
    _apply_limits(order, data.min_temp_c, data.max_temp_c)
    _set_lines(order, data.lines)
    order.reference = await _reference(session)
    session.add(order)
    await session.commit()
    await _publish_created(order, "staff", user.id)
    return await get_order(session, order.id)


async def _publish_created(order: Order, actor: Actor, actor_id: uuid.UUID) -> None:
    await events.publish(
        ORDER_CREATED,
        OrderCreated(
            order_id=order.id,
            reference=order.reference,
            source=order.source.value,
            client_id=order.client_id,
            contact_name=order.contact_name,
            company_name=order.company_name,
            actor_type=actor,
            actor_id=actor_id,
        ),
    )


# --- editing -----------------------------------------------------------------------------------


_SIMPLE_FIELDS = (
    "contact_name",
    "company_name",
    "contact_phone",
    "pickup_location",
    "destination",
    "requested_collection_date",
    "collection_date",
    "client_notes",
    "internal_notes",
    "driver_name",
    "driver_phone",
)
_NOT_NULL = ("contact_name", "contact_phone", "pickup_location", "destination", "service_type")


def _apply_changes(
    order: Order, changes: dict[str, Any], data: OrderClientUpdate | OrderOpsUpdate
) -> None:
    nulls = {k: "Cannot be empty" for k in _NOT_NULL if k in changes and changes[k] is None}
    if nulls:
        raise _field_errors(nulls)
    # Only dates that actually change are checked (an untouched old date stays valid).
    _check_not_past(
        **{
            name: changes[name]
            for name in ("requested_collection_date", "collection_date")
            if name in changes and changes[name] != getattr(order, name)
        }
    )
    for name in _SIMPLE_FIELDS:
        if name in changes:
            setattr(order, name, changes[name])
    if "vehicle_id" in changes:
        order.vehicle_id = changes["vehicle_id"]
    if "service_type" in changes:
        order.service_type = changes["service_type"]
    if {"service_type", "min_temp_c", "max_temp_c"} & changes.keys():
        _apply_limits(
            order,
            changes["min_temp_c"] if "min_temp_c" in changes else _float(order.min_temp_c),
            changes["max_temp_c"] if "max_temp_c" in changes else _float(order.max_temp_c),
        )
    if data.lines is not None:
        _set_lines(order, data.lines)


async def update_client_order(
    session: AsyncSession, client_id: uuid.UUID, order_id: uuid.UUID, data: OrderClientUpdate
) -> Order:
    order = await repository.get_for_client(session, client_id, order_id, lock=True)
    if order is None:
        raise _not_found()
    if order.status != OrderStatus.PENDING:
        raise BusinessRuleError(
            "This order can no longer be changed; send us a message instead",
            code="order_not_editable",
        )
    _apply_changes(order, data.model_dump(exclude_unset=True), data)
    await session.commit()
    return await get_order(session, order.id)


async def update_ops_order(
    session: AsyncSession, user: CurrentUser, order_id: uuid.UUID, data: OrderOpsUpdate
) -> Order:
    changes = data.model_dump(exclude_unset=True)
    if "agreed_price_rwf" in changes and user.role not in MANAGERS:
        raise PermissionDeniedError("Only an admin can change the agreed price")
    order = await repository.get(session, order_id, lock=True)
    if order is None:
        raise _not_found()
    late_ok = {"internal_notes", "agreed_price_rwf"}
    if order.status not in STAFF_EDITABLE and not changes.keys() <= late_ok:
        raise BusinessRuleError(
            "Only internal notes (and the price) can change after dispatch",
            code="order_not_editable",
        )
    if "agreed_price_rwf" in changes:
        if order.status in CLOSED:
            raise BusinessRuleError(
                "The price of a rejected or cancelled order cannot change",
                code="order_not_editable",
            )
        if changes["agreed_price_rwf"] is None:
            raise _field_errors({"agreed_price_rwf": "Enter the agreed price in RWF, above 0"})
        order.agreed_price_rwf = _decimal(changes.pop("agreed_price_rwf"))
    if order.status == OrderStatus.CONFIRMED:
        cleared: dict[str, str] = {
            k: "A confirmed order keeps its collection date and driver"
            for k in ("collection_date", "driver_name", "driver_phone")
            if k in changes and changes[k] is None
        }
        if cleared:
            raise _field_errors(cleared)
    if changes.get("vehicle_id") is not None:
        await _check_truck(session, order, changes["vehicle_id"])
    _apply_changes(order, changes, data)
    await session.commit()
    return await get_order(session, order.id)


async def _check_truck(session: AsyncSession, order: Order, vehicle_id: uuid.UUID) -> None:
    """The truck exists, is in use, and is refrigerated when the goods are cold chain."""
    vehicle = await vehicles_service.ensure_vehicle_selectable(session, vehicle_id)
    if order.service_type == ServiceType.COLD_CHAIN and vehicle.type != VehicleType.COLD_CHAIN:
        raise BusinessRuleError(
            "Cold-chain goods need a refrigerated truck",
            code="vehicle_not_cold_chain",
            details={"fields": {"vehicle_id": "Choose a cold-chain truck"}},
        )


# --- status ------------------------------------------------------------------------------------


def _transition_error(order: Order, to: OrderStatus) -> AppError:
    allowed = [s.value for s in ALLOWED[order.status]]
    return BusinessRuleError(
        f"Cannot change an order from {order.status.value} to {to.value}",
        code="invalid_status_transition",
        details={"from": order.status.value, "to": to.value, "allowed": allowed},
    )


async def change_status(
    session: AsyncSession, user: CurrentUser, order_id: uuid.UUID, change: OrderStatusChange
) -> Order:
    order = await repository.get(session, order_id, lock=True)
    if order is None:
        raise _not_found()
    old, to = order.status, change.status
    if to not in ALLOWED[old]:
        raise _transition_error(order, to)

    now = utcnow()
    if to == OrderStatus.CONFIRMED:
        collection_date = change.collection_date or order.collection_date
        driver_name = change.driver_name or order.driver_name
        driver_phone = change.driver_phone or order.driver_phone
        price = (
            change.agreed_price_rwf
            if change.agreed_price_rwf is not None
            else _float(order.agreed_price_rwf)
        )
        min_c = change.min_temp_c if change.min_temp_c is not None else _float(order.min_temp_c)
        max_c = change.max_temp_c if change.max_temp_c is not None else _float(order.max_temp_c)
        missing = [
            name
            for name, value in (
                ("collection_date", collection_date),
                ("driver_name", driver_name),
                ("driver_phone", driver_phone),
                ("agreed_price_rwf", price),
            )
            if value is None
        ]
        if order.service_type == ServiceType.COLD_CHAIN:
            missing += [n for n, v in (("min_temp_c", min_c), ("max_temp_c", max_c)) if v is None]
        if missing:
            raise BusinessRuleError(
                f"Missing: {', '.join(missing)}", code="missing_fields", details={"fields": missing}
            )
        _check_not_past(collection_date=change.collection_date)
        _apply_limits(order, min_c, max_c)
        order.collection_date = collection_date
        order.driver_name = driver_name
        order.driver_phone = driver_phone
        order.agreed_price_rwf = _decimal(price)
        order.confirmed_at = now
    elif to == OrderStatus.REJECTED:
        if not change.reason:
            raise BusinessRuleError(
                "Missing: reason", code="missing_fields", details={"fields": ["reason"]}
            )
        order.rejection_reason = change.reason
        order.rejected_at = now
    elif to == OrderStatus.CANCELLED:
        order.cancellation_reason = change.reason
        order.cancelled_at = now
    elif to == OrderStatus.DISPATCHED:
        vehicle_id = change.vehicle_id or order.vehicle_id
        driver_name = change.driver_name or order.driver_name
        driver_phone = change.driver_phone or order.driver_phone
        missing = [
            name
            for name, value in (
                ("vehicle_id", vehicle_id),
                ("driver_name", driver_name),
                ("driver_phone", driver_phone),
            )
            if value is None
        ]
        if missing or vehicle_id is None:
            raise BusinessRuleError(
                f"Missing: {', '.join(missing)}", code="missing_fields", details={"fields": missing}
            )
        await _check_truck(session, order, vehicle_id)
        order.vehicle_id = vehicle_id
        order.driver_name, order.driver_phone = driver_name, driver_phone
        order.dispatched_at = now
    elif to == OrderStatus.DELIVERED:
        order.received_by_name = change.received_by_name
        order.delivered_at = now

    order.status = to
    await session.commit()
    await _publish_status(order, old, "staff", user.id, change.reason)
    return await get_order(session, order.id)


async def cancel_client_order(
    session: AsyncSession, client_id: uuid.UUID, order_id: uuid.UUID, data: OrderCancelIn
) -> Order:
    order = await repository.get_for_client(session, client_id, order_id, lock=True)
    if order is None:
        raise _not_found()
    if order.status != OrderStatus.PENDING:
        raise BusinessRuleError(
            "This order is already confirmed or closed; send us a message to change it",
            code="invalid_status_transition",
            details={"from": order.status.value, "to": "cancelled", "allowed": []},
        )
    old = order.status
    order.status = OrderStatus.CANCELLED
    order.cancellation_reason = data.reason
    order.cancelled_at = utcnow()
    await session.commit()
    await _publish_status(order, old, "client", client_id, data.reason)
    return await get_order(session, order.id)


# --- for `clients` (ops list and detail) -------------------------------------------------------


async def client_order_stats(
    session: AsyncSession, client_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ClientOrderStats]:
    counts = await repository.status_counts_by_client(session, client_ids)
    money = await repository.money_by_client(session, client_ids)
    live = ("confirmed", "dispatched", "delivered")
    stats: dict[uuid.UUID, ClientOrderStats] = {}
    for client_id in client_ids:
        c, m = counts.get(client_id, {}), money.get(client_id, {})

        def total(statuses: Sequence[str], key: str, m: dict[str, dict[str, float]] = m) -> float:
            return sum(m.get(st, {}).get(key, 0.0) for st in statuses)

        stats[client_id] = ClientOrderStats(
            orders_count=sum(c.values()),
            order_counts={st.value: c.get(st.value, 0) for st in OrderStatus},
            ordered_rwf=total(live, "price"),
            paid_rwf=total(live, "paid"),
            owed_rwf=total(("delivered",), "due"),
            open_rwf=total(("confirmed", "dispatched"), "due"),
        )
    return stats


async def recent_orders_for_client(
    session: AsyncSession, client_id: uuid.UUID, limit: int = 20
) -> list[OrderOpsListOut]:
    orders, _ = await repository.list_orders(
        session, OrderFilters(client_id=client_id), offset=0, limit=limit
    )
    return await to_ops_list(session, orders)


# --- for `sales` -------------------------------------------------------------------------------

PAYABLE = (OrderStatus.CONFIRMED, OrderStatus.DISPATCHED, OrderStatus.DELIVERED)


async def get_payable_order(session: AsyncSession, order_id: uuid.UUID) -> Order:
    """An order that can take a payment: it exists (404) and has a confirmed price (422)."""
    order = await get_order(session, order_id)
    if order.status not in PAYABLE:
        raise BusinessRuleError(
            "Payments can be recorded once the order is confirmed (and not after it is closed)",
            code="order_not_payable",
            details={"fields": {"order_id": "This order cannot take a payment"}},
        )
    return order


async def add_to_paid(session: AsyncSession, order_id: uuid.UUID, delta: Decimal) -> None:
    """Moves the order's paid total by `delta`. No commit: `sales` commits with the sale."""
    order = await repository.get(session, order_id, lock=True)
    if order is None:
        raise _not_found()
    order.amount_paid_rwf = (order.amount_paid_rwf or Decimal(0)) + delta


async def references_by_ids(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    return await repository.references_by_ids(session, ids) if ids else {}


# --- for `incidents` and the truck page ---------------------------------------------------------


OPEN_STATUSES = (OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.DISPATCHED)


async def dashboard_counts(session: AsyncSession) -> dict[OrderStatus, int]:
    """Dashboard: pending / confirmed / dispatched now, and the final statuses reached today."""
    return await repository.counts_by_status(
        session, OPEN_STATUSES, business_day_start_utc(business_today())
    )


async def carried_order(session: AsyncSession, vehicle_id: uuid.UUID) -> Order | None:
    """The order this truck is carrying now: its latest `dispatched` order (None when empty)."""
    return await repository.carried_by_vehicle(session, vehicle_id)


async def order_on_trip_at(
    session: AsyncSession, vehicle_id: uuid.UUID, at: datetime
) -> Order | None:
    """The order this truck was carrying at `at` (readings are matched to orders by time)."""
    return await repository.on_trip_at(session, vehicle_id, at)


async def backdate_dispatch_for_sample(
    session: AsyncSession, order_id: uuid.UUID, at: datetime
) -> None:
    """Sample data only (app/sample_data.py): the sample trucks have been on the road for a few
    hours, so their readings belong to the trip (readings are matched to orders by time)."""
    order = await get_order(session, order_id)
    order.dispatched_at = at
    await session.commit()


async def backdate_for_import(session: AsyncSession, order_id: uuid.UUID, at: datetime) -> None:
    """Imported history only (app/import_sales.py): a delivered order entered today gets the
    real trip's day and time, so lists and reports show it when it happened."""
    order = await get_order(session, order_id)
    order.created_at = at
    order.confirmed_at = at
    order.dispatched_at = at
    order.delivered_at = at
    order.collection_date = at.date()
    await session.commit()


async def set_trip_for_import(
    session: AsyncSession, order_id: uuid.UUID, dispatched: datetime, delivered: datetime
) -> None:
    """Imported history only (app/seed_incidents.py): the trip's real length, so readings sent
    for it are matched to it (readings belong to the order on the truck at their time)."""
    order = await get_order(session, order_id)
    order.dispatched_at = dispatched
    order.delivered_at = delivered
    await session.commit()


async def dispatched_cold_chain_orders(session: AsyncSession) -> Sequence[Order]:
    """Cold-chain orders on the road now, with their truck (the no-data check)."""
    return await repository.dispatched_cold_chain(session)


async def orders_for_vehicle(
    session: AsyncSession, vehicle_id: uuid.UUID, params: PageParams
) -> tuple[Sequence[Order], int]:
    """Orders that used this truck, newest first."""
    return await repository.list_orders(
        session, OrderFilters(vehicle_id=vehicle_id), offset=params.offset, limit=params.limit
    )
