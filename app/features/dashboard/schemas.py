"""Pydantic request/response models for `dashboard`. See docs/specs/dashboard.md."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.features.incidents.schemas import IncidentRead
from app.features.orders.models import OrderStatus
from app.features.orders.schemas import OrderOpsListOut
from app.features.sales.schemas import SaleRead

TileState = Literal["normal", "high", "low", "offline", "no_data", "not_in_service"]


class VehicleTile(BaseModel):
    """One active cold-chain truck: its newest reading, judged against the limits of the order
    it carries now (no limits when it carries none)."""

    vehicle_id: uuid.UUID
    plate: str
    in_service: bool
    order_id: uuid.UUID | None
    order_reference: str | None
    min_temp_c: float | None
    max_temp_c: float | None
    temperature_c: float | None
    measured_at: datetime | None
    state: TileState
    has_active_incident: bool


class DashboardRead(BaseModel):
    """Everything the home screen needs in one call. Sections a role may not see are null:
    `vehicles` and `active_incidents` for admin and staff, the sales for admin and accountant."""

    orders_by_status: dict[OrderStatus, int]
    new_client_orders: list[OrderOpsListOut]
    recent_sales: list[SaleRead] | None
    sales_today_total: float | None
    vehicles: list[VehicleTile] | None
    active_incidents: list[IncidentRead] | None
    generated_at: datetime
