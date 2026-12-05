"""Pydantic response models for `reports`. See docs/specs/reports.md."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.features.incidents.schemas import IncidentRead
from app.features.orders.schemas import OrderOpsListOut
from app.features.sales.models import PaymentMethod
from app.features.sales.schemas import SaleRead

Bucket = Literal["raw", "15m", "1h", "1d"]


class OrdersReportRow(OrderOpsListOut):
    """The order list fields plus the lifecycle times, for lead times and outcomes."""

    confirmed_at: datetime | None
    dispatched_at: datetime | None
    rejected_at: datetime | None
    cancelled_at: datetime | None
    rejection_reason: str | None


class OrdersReport(BaseModel):
    rows: list[OrdersReportRow]
    counts_by_status: dict[str, int]
    counts_by_service_type: dict[str, int]


class VehicleTotal(BaseModel):
    vehicle_id: uuid.UUID
    plate: str
    total: float


class PaymentMethodTotal(BaseModel):
    payment_method: PaymentMethod
    total: float


class SalesReport(BaseModel):
    rows: list[SaleRead]
    totals_by_vehicle: list[VehicleTotal]
    totals_by_payment_method: list[PaymentMethodTotal]
    grand_total: float


class IncidentsReport(BaseModel):
    rows: list[IncidentRead]
    counts_by_type: dict[str, int]
    mean_minutes_to_acknowledge: int | None
    mean_minutes_to_resolve: int | None


class TemperatureBucket(BaseModel):
    bucket_start: datetime
    min: float
    avg: float
    max: float
    count: int


class TemperatureReport(BaseModel):
    vehicle_id: uuid.UUID
    bucket: Bucket
    buckets: list[TemperatureBucket]


class OfflinePeriodRow(BaseModel):
    """A stretch with no data from a truck on a cold-chain trip (a No data incident):
    `id` is the incident's id; `ended_at` is when readings came back (null: still quiet)."""

    id: uuid.UUID
    vehicle_id: uuid.UUID
    vehicle_plate: str | None
    order_id: uuid.UUID | None
    started_at: datetime
    detected_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None


class OfflineVehicleTotal(BaseModel):
    vehicle_id: uuid.UUID
    plate: str
    total_seconds: int


class OfflinePeriodsReport(BaseModel):
    rows: list[OfflinePeriodRow]
    totals_by_vehicle: list[OfflineVehicleTotal]
