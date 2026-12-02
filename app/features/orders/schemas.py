"""Pydantic request/response models for `orders`. See docs/specs/orders.md.

Staff shapes (`...Ops...`) match the staff app's types exactly; client shapes (`...Client...`)
are allow-lists: internal fields are simply not declared (ADR 0006). Money and °C go out as JSON
numbers. Every request body rejects unknown fields.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.core.phone import Phone
from app.features.orders.models import OrderSource, OrderStatus, ServiceType


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


Required255 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Optional255 = Annotated[str | None, Field(max_length=255), AfterValidator(_strip_or_none)]
Notes = Annotated[str | None, Field(max_length=5000), AfterValidator(_strip_or_none)]
DriverName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Temperature = Annotated[float, Field(ge=-40, le=30)]
Price = Annotated[float, Field(gt=0, le=1_000_000_000)]
Reason = Annotated[str | None, Field(max_length=1000), AfterValidator(_strip_or_none)]
PaymentStatus = Literal["unpaid", "partly_paid", "paid", "overpaid"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineIn(_In):
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    quantity: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


Lines = Annotated[list[LineIn], Field(min_length=1, max_length=50)]


class LineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    description: str
    quantity: str


# --- requests ----------------------------------------------------------------------------------


class OrderClientCreate(_In):
    service_type: ServiceType
    pickup_location: Required255
    destination: Required255
    requested_collection_date: date | None = None
    client_notes: Notes = None
    contact_name: Optional255 = None
    company_name: Optional255 = None
    contact_phone: Phone | None = None
    min_temp_c: Temperature | None = None
    max_temp_c: Temperature | None = None
    lines: Lines


class OrderClientUpdate(_In):
    """Only the fields sent change; `lines` replaces every line."""

    service_type: ServiceType | None = None
    pickup_location: Required255 | None = None
    destination: Required255 | None = None
    requested_collection_date: date | None = None
    client_notes: Notes = None
    contact_name: Optional255 = None
    company_name: Optional255 = None
    contact_phone: Phone | None = None
    min_temp_c: Temperature | None = None
    max_temp_c: Temperature | None = None
    lines: Lines | None = None


class OrderCancelIn(_In):
    reason: Reason = None


class OrderOpsCreate(_In):
    client_id: uuid.UUID | None = None
    contact_name: Optional255 = None
    company_name: Optional255 = None
    contact_phone: Phone | None = None
    service_type: ServiceType
    pickup_location: Required255
    destination: Required255
    requested_collection_date: date | None = None
    client_notes: Notes = None
    internal_notes: Notes = None
    min_temp_c: Temperature | None = None
    max_temp_c: Temperature | None = None
    lines: Lines


class OrderOpsUpdate(_In):
    """Only the fields sent change. `agreed_price_rwf` needs the admin role."""

    contact_name: Optional255 = None
    company_name: Optional255 = None
    contact_phone: Phone | None = None
    service_type: ServiceType | None = None
    pickup_location: Required255 | None = None
    destination: Required255 | None = None
    requested_collection_date: date | None = None
    collection_date: date | None = None
    client_notes: Notes = None
    internal_notes: Notes = None
    min_temp_c: Temperature | None = None
    max_temp_c: Temperature | None = None
    driver_name: Annotated[str | None, Field(max_length=120), AfterValidator(_strip_or_none)] = None
    driver_phone: Phone | None = None
    agreed_price_rwf: Price | None = None
    vehicle_id: uuid.UUID | None = Field(
        default=None, description="The truck (while pending or confirmed)"
    )
    lines: Lines | None = None


class OrderStatusChange(_In):
    status: OrderStatus
    reason: Reason = None
    collection_date: date | None = None
    driver_name: DriverName | None = None
    driver_phone: Phone | None = None
    min_temp_c: Temperature | None = None
    max_temp_c: Temperature | None = None
    agreed_price_rwf: Price | None = None
    vehicle_id: uuid.UUID | None = Field(default=None, description="Dispatch: the truck")
    received_by_name: Annotated[
        str | None, Field(max_length=120), AfterValidator(_strip_or_none)
    ] = Field(default=None, description="Delivered: who received the goods")


# --- responses ---------------------------------------------------------------------------------


class OrderClientSummary(BaseModel):
    id: uuid.UUID
    type: Literal["individual", "business"]
    full_name: str
    company_name: str | None
    email: str
    phone: str


class OrderOpsListOut(BaseModel):
    id: uuid.UUID
    reference: str
    status: OrderStatus
    source: OrderSource
    service_type: ServiceType
    client_id: uuid.UUID | None
    contact_name: str
    company_name: str | None
    contact_phone: str
    pickup_location: str
    destination: str
    requested_collection_date: date | None
    collection_date: date | None
    vehicle_id: uuid.UUID | None
    vehicle_plate: str | None
    driver_name: str | None
    driver_phone: str | None
    min_temp_c: float | None
    max_temp_c: float | None
    unread_messages: int
    goods_summary: str
    agreed_price_rwf: float | None
    amount_paid_rwf: float
    balance_rwf: float | None
    payment_status: PaymentStatus
    delivered_at: datetime | None
    created_at: datetime
    updated_at: datetime


class OrderOpsOut(OrderOpsListOut):
    client_notes: str | None
    internal_notes: str | None
    lines: list[LineOut]
    rejection_reason: str | None
    cancellation_reason: str | None
    confirmed_at: datetime | None
    dispatched_at: datetime | None
    rejected_at: datetime | None
    cancelled_at: datetime | None
    received_by_name: str | None
    created_by_staff_id: uuid.UUID | None
    client: OrderClientSummary | None


class OrderClientListOut(BaseModel):
    id: uuid.UUID
    reference: str
    status: OrderStatus
    service_type: ServiceType
    pickup_location: str
    destination: str
    requested_collection_date: date | None
    collection_date: date | None
    goods_summary: str
    agreed_price_rwf: float | None = Field(description="Shown once the order is confirmed")
    amount_paid_rwf: float | None = Field(description="Shown with the price")
    balance_rwf: float | None = Field(description="Agreed price minus paid; negative when overpaid")
    payment_status: PaymentStatus | None = Field(description="Shown with the price")
    unread_messages: int
    created_at: datetime
    updated_at: datetime


class OrderClientOut(OrderClientListOut):
    contact_name: str
    company_name: str | None
    contact_phone: str
    client_notes: str | None
    min_temp_c: float | None
    max_temp_c: float | None
    lines: list[LineOut]
    rejection_reason: str | None
    cancellation_reason: str | None
    confirmed_at: datetime | None
    dispatched_at: datetime | None
    delivered_at: datetime | None
    rejected_at: datetime | None
    cancelled_at: datetime | None
    vehicle_plate: str | None = Field(description="Only once dispatched")
    driver_name: str | None = Field(description="Only once dispatched")
    driver_phone: str | None = Field(description="Only once dispatched")


class ClientOrderStats(BaseModel):
    """For `clients` (ops list / detail): counts and money across one client's orders."""

    orders_count: int
    order_counts: dict[str, int]
    ordered_rwf: float
    paid_rwf: float
    owed_rwf: float
    open_rwf: float
