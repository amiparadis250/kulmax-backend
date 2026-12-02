"""Pydantic request/response models for `tracking`. See docs/specs/tracking.md."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class PositionRead(BaseModel):
    lat: float
    lng: float
    speed_kmh: float | None
    measured_at: datetime


class VehiclePositionRead(BaseModel):
    vehicle_id: uuid.UUID
    plate: str
    lat: float
    lng: float
    speed_kmh: float | None
    heading_deg: int | None
    measured_at: datetime
    stale: bool
