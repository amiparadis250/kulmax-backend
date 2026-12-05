"""Events published by `incidents` (consumed by `notifications` in Phase 6)."""

import uuid
from dataclasses import dataclass, field

INCIDENTS_OPENED = "incidents.opened"
INCIDENT_ACKNOWLEDGED = "incident.acknowledged"
INCIDENT_RESOLVED = "incident.resolved"
INCIDENT_RECOVERED = "incident.recovered"


@dataclass(frozen=True)
class OpenedItem:
    incident_id: uuid.UUID
    type: str
    vehicle_id: uuid.UUID
    order_id: uuid.UUID | None


@dataclass(frozen=True)
class IncidentsOpened:
    """One per high/low incident; one per no-data check run (grouped)."""

    items: list[OpenedItem] = field(default_factory=list)
    grouped: bool = False


@dataclass(frozen=True)
class IncidentChanged:
    incident_id: uuid.UUID
    by: uuid.UUID | None  # None: closed automatically (No data on delivery)


@dataclass(frozen=True)
class IncidentRecovered:
    """Back to normal (or data again); the incident stays open for a person to resolve."""

    incident_id: uuid.UUID
    type: str
    vehicle_id: uuid.UUID
    order_id: uuid.UUID | None
