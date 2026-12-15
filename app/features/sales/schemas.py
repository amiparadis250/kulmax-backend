"""Pydantic request/response models for `sales`. See docs/specs/sales.md.

`SaleRead` / `SaleCreate` match the staff app's types; amounts are JSON numbers.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.features.sales.models import PaymentMethod


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


Place = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Amount = Annotated[float, Field(gt=0, le=1_000_000_000)]
Reference = Annotated[str | None, Field(max_length=100), AfterValidator(_strip_or_none)]
Note = Annotated[str | None, Field(max_length=2000), AfterValidator(_strip_or_none)]
ClientName = Annotated[str | None, Field(max_length=255), AfterValidator(_strip_or_none)]
ClientPhone = Annotated[str | None, Field(max_length=30), AfterValidator(_strip_or_none)]
# A rough trip distance typed by staff, not a measured one (one decimal).
EstimatedDistance = Annotated[float, Field(gt=0, le=5000)]
CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaleCreate(_In):
    sale_date: date
    origin: Place
    destination: Place
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    amount: Amount
    payment_method: PaymentMethod
    payment_reference: Reference = None
    # The money account it was received into (finance.md); optional.
    account_id: uuid.UUID | None = None
    note: Note = None
    category_id: uuid.UUID
    # One-off sale: a client account, or a typed name (+ phone). A payment takes the order's.
    client_id: uuid.UUID | None = None
    client_name: ClientName = None
    client_phone: ClientPhone = None
    estimated_distance_km: EstimatedDistance | None = None


class SaleUpdate(_In):
    """Correct a wrong sale; only the fields sent change. `order_id: null` unlinks it."""

    sale_date: date | None = None
    origin: Place | None = None
    destination: Place | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    amount: Amount | None = None
    payment_method: PaymentMethod | None = None
    payment_reference: Reference = None
    account_id: uuid.UUID | None = None
    note: Note = None
    category_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None
    client_name: ClientName = None
    client_phone: ClientPhone = None
    estimated_distance_km: EstimatedDistance | None = None


class SaleRead(BaseModel):
    id: uuid.UUID
    sale_date: date
    origin: str
    destination: str
    vehicle_id: uuid.UUID | None
    vehicle_plate: str | None
    order_id: uuid.UUID | None
    order_reference: str | None
    amount: float
    currency: Literal["RWF"]
    payment_method: PaymentMethod
    payment_reference: str | None
    account_id: uuid.UUID | None
    account_name: str | None
    note: str | None
    client_id: uuid.UUID | None
    client_name: str | None
    client_phone: str | None
    category_id: uuid.UUID | None
    category_name: str | None
    estimated_distance_km: float | None
    recorded_by: uuid.UUID
    recorded_by_name: str
    edited_at: datetime | None
    edited_by_name: str | None
    created_at: datetime


class SalePage(BaseModel):
    """`Page[SaleRead]` plus the total amount of everything the filter matches."""

    items: list[SaleRead]
    total: int
    page: int
    limit: int
    total_amount: float


class PaymentClientOut(BaseModel):
    """What a client sees of a payment on their order."""

    id: uuid.UUID
    sale_date: date
    amount: float
    payment_method: PaymentMethod
    payment_reference: str | None


class SaleCategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_active: bool
    sales_count: int


class SaleCategoryCreate(_In):
    name: CategoryName


class SaleCategoryUpdate(_In):
    """Only the fields sent change. Deactivate instead of deleting."""

    name: CategoryName | None = None
    is_active: bool | None = None
