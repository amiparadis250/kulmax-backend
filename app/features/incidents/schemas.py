"""Pydantic request/response models for `incidents`. See docs/specs/incidents.md."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.features.incidents.models import IncidentStatus, IncidentType
from app.features.readings.schemas import ReadingRead
from app.features.tracking.schemas import PositionRead


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution_note: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class IncidentRead(BaseModel):
    id: uuid.UUID
    vehicle_id: uuid.UUID
    vehicle_plate: str
    order_id: uuid.UUID | None
    order_reference: str | None
    type: IncidentType
    status: IncidentStatus
    opened_at: datetime
    acknowledged_by: uuid.UUID | None
    acknowledged_by_name: str | None
    acknowledged_at: datetime | None
    resolved_by: uuid.UUID | None
    resolved_by_name: str | None
    resolved_at: datetime | None
    resolution_note: str | None
    peak_temperature_c: float | None
    limit_min_c: float | None
    limit_max_c: float | None
    recovered_at: datetime | None
    lat: float | None
    lng: float | None


class IncidentSettingsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    out_of_range_minutes: int
    no_data_minutes: int
    first_data_minutes: int
    door_open_minutes: int
    cooling_off_minutes: int


Minutes = Annotated[int, Field(ge=1, le=120)]


class IncidentSettingsUpdate(BaseModel):
    """Only the fields sent change."""

    model_config = ConfigDict(extra="forbid")

    out_of_range_minutes: Minutes | None = None
    no_data_minutes: Minutes | None = None
    first_data_minutes: Minutes | None = None
    door_open_minutes: Minutes | None = None
    cooling_off_minutes: Minutes | None = None


class ReminderRead(BaseModel):
    sent_at: datetime
    channel: Literal["whatsapp", "email"]
    recipient: str
    status: Literal["sent", "failed"]


class IncidentDetail(IncidentRead):
    readings: list[ReadingRead]
    positions: list[PositionRead]
    reminders: list[ReminderRead]
