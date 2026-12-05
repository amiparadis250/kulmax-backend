"""Pydantic request/response models for `readings`. See docs/specs/readings.md."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RejectedReading(BaseModel):
    index: int
    reason: str


class IngestResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: list[RejectedReading]
    positions: int
    # No Kulmax truck has the plate sent: nothing stored, the batch is logged for the admin.
    unmatched_plate: bool
    # False for a test API key: everything was checked and matched, nothing stored.
    stored: bool
    vehicle_id: uuid.UUID | None
    # The orders the readings were matched to (by time), oldest first.
    orders: list[uuid.UUID]


class ReadingRead(BaseModel):
    id: uuid.UUID
    vehicle_id: uuid.UUID
    order_id: uuid.UUID | None
    device_id: str | None
    temperature_c: float
    measured_at: datetime
    received_at: datetime
    humidity_pct: int | None
    door_open: bool | None
    cooling_on: bool | None
    battery_pct: int | None
    power_source: str | None
    signal_dbm: int | None


class LatestReadingRead(BaseModel):
    """One row per active cold-chain truck: its newest reading and position (or nulls)."""

    vehicle_id: uuid.UUID
    plate: str
    in_service: bool
    temperature_c: float | None
    measured_at: datetime | None
    humidity_pct: int | None
    door_open: bool | None
    cooling_on: bool | None
    battery_pct: int | None
    power_source: str | None
    signal_dbm: int | None
    lat: float | None
    lng: float | None
    speed_kmh: float | None
    heading_deg: int | None
    position_at: datetime | None


class UnmatchedBatchRead(BaseModel):
    """A batch whose plate matched no truck (admin: add the truck, or fix the gateway)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plate: str
    device_id: str | None
    reading_count: int
    first_measured_at: datetime | None
    last_measured_at: datetime | None
    received_at: datetime
