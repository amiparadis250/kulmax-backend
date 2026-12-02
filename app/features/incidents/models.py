"""SQLAlchemy models owned by `incidents`. See docs/specs/incidents.md."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Numeric, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class IncidentType(StrEnum):
    HIGH = "high"
    LOW = "low"
    OFFLINE = "offline"


class IncidentStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


def _str_enum(enum: type[StrEnum], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=15,
        values_callable=lambda members: [m.value for m in members],
    )


class Incident(EntityMixin, Base):
    __tablename__ = "incidents"
    __table_args__ = (
        # At most one unresolved incident per sensor and type.
        Index(
            "uq_incidents_unresolved_sensor_type",
            "sensor_id",
            "type",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
        ),
        Index("ix_incidents_opened_at", "opened_at"),
    )

    sensor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sensors.id"), index=True)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"), index=True)
    # The order the truck was carrying when it opened (limits come from it); null when empty.
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    type: Mapped[IncidentType] = mapped_column(_str_enum(IncidentType, "incident_type"))
    status: Mapped[IncidentStatus] = mapped_column(
        _str_enum(IncidentStatus, "incident_status"), default=IncidentStatus.OPEN
    )
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)
    first_reading_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("readings.id"))
    latest_reading_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("readings.id"))
    peak_temperature_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    offline_period_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sensor_offline_periods.id")
    )
    limit_min_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    limit_max_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # The truck's last known position when the incident opened.
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
