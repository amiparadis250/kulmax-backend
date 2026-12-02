"""SQLAlchemy models owned by `readings`. See docs/specs/readings.md."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class Reading(EntityMixin, Base):
    """One measurement from a truck's sensor (temperature plus what the gateway reports)."""

    __tablename__ = "readings"
    __table_args__ = (
        UniqueConstraint("sensor_id", "measured_at", name="uq_readings_sensor_measured_at"),
        Index("ix_readings_vehicle_measured_at", "vehicle_id", "measured_at"),
    )

    sensor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sensors.id"))
    # The sensor's truck when the reading arrived (moving the sensor later doesn't change it).
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    temperature_c: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    humidity_pct: Mapped[int | None] = mapped_column(SmallInteger)
    door_open: Mapped[bool | None] = mapped_column(Boolean)
    cooling_on: Mapped[bool | None] = mapped_column(Boolean)
    battery_pct: Mapped[int | None] = mapped_column(SmallInteger)
    power_source: Mapped[str | None] = mapped_column(String(20))
    signal_dbm: Mapped[int | None] = mapped_column(SmallInteger)
