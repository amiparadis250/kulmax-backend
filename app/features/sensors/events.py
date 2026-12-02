"""Events published by `sensors` (consumed by `incidents`; notifications in Phase 6)."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

SENSORS_OFFLINE_DETECTED = "sensors.offline_detected"
SENSOR_BACK_ONLINE = "sensor.back_online"


@dataclass(frozen=True)
class OfflineItem:
    sensor_id: uuid.UUID
    vehicle_id: uuid.UUID | None
    offline_period_id: uuid.UUID
    last_seen_at: datetime | None


@dataclass(frozen=True)
class SensorsOfflineDetected:
    """One event per check run, listing every sensor found offline (so alerts can be grouped)."""

    detected_at: datetime
    items: list[OfflineItem] = field(default_factory=list)


@dataclass(frozen=True)
class SensorBackOnline:
    sensor_id: uuid.UUID
    vehicle_id: uuid.UUID | None
    offline_period_id: uuid.UUID
    ended_at: datetime
