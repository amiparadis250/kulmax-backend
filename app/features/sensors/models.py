"""SQLAlchemy models owned by `sensors`. See docs/specs/sensors.md."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, SmallInteger, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class Sensor(EntityMixin, Base):
    __tablename__ = "sensors"

    device_id: Mapped[str] = mapped_column(String(64), unique=True)
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"), index=True)
    offline_after_minutes: Mapped[int] = mapped_column(Integer, default=45, server_default="45")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # SHA-256 of the device token; the token itself is shown once and never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    firmware: Mapped[str | None] = mapped_column(String(40))
    # When the sensor started being watched for offline (assigned to a truck); baseline for a
    # sensor that never reported.
    monitored_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_position_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # From the newest reading (shown in admin screens).
    battery_pct: Mapped[int | None] = mapped_column(SmallInteger)
    signal_dbm: Mapped[int | None] = mapped_column(SmallInteger)
    power_source: Mapped[str | None] = mapped_column(String(20))


class SensorOfflinePeriod(EntityMixin, Base):
    __tablename__ = "sensor_offline_periods"
    __table_args__ = (
        # At most one open period per sensor.
        Index(
            "uq_sensor_offline_periods_open",
            "sensor_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    sensor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sensors.id"), index=True)
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
