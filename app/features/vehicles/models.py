"""SQLAlchemy models owned by `vehicles`. See docs/specs/vehicles.md."""

from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class VehicleType(StrEnum):
    COLD_CHAIN = "cold_chain"
    OTHER = "other"


class Vehicle(EntityMixin, Base):
    __tablename__ = "vehicles"
    __table_args__ = (CheckConstraint("capacity_kg > 0", name="capacity_kg_positive"),)

    # Normalised: upper-case, no spaces (`RAE451B`); the apps display `RAE 451 B`.
    plate: Mapped[str] = mapped_column(String(20), unique=True)
    type: Mapped[VehicleType] = mapped_column(
        Enum(
            VehicleType,
            name="vehicle_type",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    # Load the truck can carry, in whole kilograms. Optional.
    capacity_kg: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Not in service = parked: no alerts, not offered for new dispatches.
    in_service: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Inactive = sold / retired: hidden from pickers; never deleted (sales and orders keep it).
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
