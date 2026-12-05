"""Events published by `readings` (consumed by `incidents`)."""

import uuid
from dataclasses import dataclass
from datetime import datetime

READING_RECORDED = "reading.recorded"


@dataclass(frozen=True)
class ReadingRecorded:
    reading_id: uuid.UUID
    vehicle_id: uuid.UUID
    order_id: uuid.UUID | None
    temperature_c: float
    measured_at: datetime
    door_open: bool | None = None
    cooling_on: bool | None = None
