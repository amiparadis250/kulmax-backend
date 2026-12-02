"""Pydantic request/response models for `sensors`. See docs/specs/sensors.md."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SensorCreate(_In):
    device_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    vehicle_id: uuid.UUID | None = None
    offline_after_minutes: Annotated[int, Field(ge=5, le=1440)] = 45


class SensorUpdate(_In):
    """`vehicle_id: null` unassigns the sensor (spare)."""

    vehicle_id: uuid.UUID | None = None
    offline_after_minutes: Annotated[int, Field(ge=5, le=1440)] | None = None
    is_active: bool | None = None


class SensorRead(BaseModel):
    id: uuid.UUID
    device_id: str
    vehicle_id: uuid.UUID | None
    offline_after_minutes: int
    last_seen_at: datetime | None
    is_active: bool
    online: bool
    token_rotated_at: datetime
    firmware: str | None
    last_position_at: datetime | None
    battery_pct: int | None
    signal_dbm: int | None
    power_source: str | None
    created_at: datetime
    updated_at: datetime


class SensorCreated(SensorRead):
    """Returned once on create: the token is never shown again."""

    device_token: str


class SensorTokenRead(BaseModel):
    device_token: str


class OfflinePeriodRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sensor_id: uuid.UUID
    vehicle_id: uuid.UUID | None
    started_at: datetime
    detected_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None
