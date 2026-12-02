"""SQLAlchemy models owned by `tracking`. See docs/specs/tracking.md."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, SmallInteger, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class Position(EntityMixin, Base):
    """One GPS point, taken from a gateway reading."""

    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("sensor_id", "measured_at", name="uq_positions_sensor_measured_at"),
        Index("ix_positions_vehicle_measured_at", "vehicle_id", "measured_at"),
    )

    sensor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sensors.id"))
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))


class VehiclePosition(Base):
    """The latest known position of each truck (the live map). Never moves back in time."""

    __tablename__ = "vehicle_positions"

    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"), primary_key=True)
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    heading_deg: Mapped[int | None] = mapped_column(SmallInteger)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
