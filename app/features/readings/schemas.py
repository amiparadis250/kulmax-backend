"""Pydantic request/response models for `readings`. See docs/specs/readings.md."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class RejectedReading(BaseModel):
    index: int
    reason: str


class IngestResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: list[RejectedReading]
    positions: int


class ReadingRead(BaseModel):
    id: uuid.UUID
    sensor_id: uuid.UUID
    vehicle_id: uuid.UUID | None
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
    sensor_id: uuid.UUID | None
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
