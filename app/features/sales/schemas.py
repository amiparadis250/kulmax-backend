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
    note: Note = None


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
    note: Note = None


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
    note: str | None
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
