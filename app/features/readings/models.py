"""SQLAlchemy models owned by `readings`. See docs/specs/readings.md (Phase 5 contract)."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class Reading(EntityMixin, Base):
    """One measurement from a truck, as the hardware provider's gateway reports it."""

    __tablename__ = "readings"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "measured_at", name="uq_readings_vehicle_measured_at"),
        Index("ix_readings_vehicle_measured_at", "vehicle_id", "measured_at"),
    )

    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    # The order the truck was carrying at `measured_at` (null: empty truck).
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    # The provider's device id, for tracing only (Kulmax keeps no device registry).
    device_id: Mapped[str | None] = mapped_column(String(64))
    temperature_c: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    humidity_pct: Mapped[int | None] = mapped_column(SmallInteger)
    door_open: Mapped[bool | None] = mapped_column(Boolean)
    cooling_on: Mapped[bool | None] = mapped_column(Boolean)
    battery_pct: Mapped[int | None] = mapped_column(SmallInteger)
    power_source: Mapped[str | None] = mapped_column(String(20))
    signal_dbm: Mapped[int | None] = mapped_column(SmallInteger)


class IngestUnmatched(EntityMixin, Base):
    """A batch whose plate matches no Kulmax truck: logged so the admin can add the truck."""

    __tablename__ = "ingest_unmatched"

    plate: Mapped[str] = mapped_column(String(20))
    device_id: Mapped[str | None] = mapped_column(String(64))
    reading_count: Mapped[int] = mapped_column(Integer)
    first_measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
