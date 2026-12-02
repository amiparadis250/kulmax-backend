"""SQLAlchemy models owned by `orders`. See docs/specs/orders.md."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, EntityMixin


class OrderStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    DISPATCHED = "dispatched"
    DELIVERED = "delivered"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class ServiceType(StrEnum):
    COLD_CHAIN = "cold_chain"
    OTHER = "other"


class OrderSource(StrEnum):
    CLIENT_PORTAL = "client_portal"
    STAFF = "staff"


def _str_enum(enum: type[StrEnum], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class Order(EntityMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "(min_temp_c IS NULL AND max_temp_c IS NULL)"
            " OR (min_temp_c IS NOT NULL AND max_temp_c IS NOT NULL AND min_temp_c < max_temp_c)",
            name="temp_limits_pair",
        ),
        CheckConstraint("agreed_price_rwf IS NULL OR agreed_price_rwf > 0", name="price_positive"),
        Index("ix_orders_status_created_at", "status", "created_at"),
    )

    reference: Mapped[str] = mapped_column(String(20), unique=True)
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"), index=True)
    source: Mapped[OrderSource] = mapped_column(_str_enum(OrderSource, "order_source"))
    created_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    contact_name: Mapped[str] = mapped_column(String(255))
    company_name: Mapped[str | None] = mapped_column(String(255))
    contact_phone: Mapped[str] = mapped_column(String(30))
    service_type: Mapped[ServiceType] = mapped_column(_str_enum(ServiceType, "service_type"))
    pickup_location: Mapped[str] = mapped_column(String(255))
    destination: Mapped[str] = mapped_column(String(255))
    requested_collection_date: Mapped[date | None] = mapped_column(Date)
    collection_date: Mapped[date | None] = mapped_column(Date, index=True)
    min_temp_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    max_temp_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    client_notes: Mapped[str | None] = mapped_column(Text)
    internal_notes: Mapped[str | None] = mapped_column(Text)
    agreed_price_rwf: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Sum of the order's sales, kept in step by `sales` in the same transaction (sales.md).
    amount_paid_rwf: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal(0), server_default="0"
    )
    driver_name: Mapped[str | None] = mapped_column(String(120))
    driver_phone: Mapped[str | None] = mapped_column(String(30))
    # Assigned at dispatch (Phase 5).
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    received_by_name: Mapped[str | None] = mapped_column(String(120))
    collection_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    collection_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    delivery_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    delivery_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    status: Mapped[OrderStatus] = mapped_column(
        _str_enum(OrderStatus, "order_status"), default=OrderStatus.PENDING
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    lines: Mapped[list["OrderLine"]] = relationship(
        back_populates="order",
        order_by="OrderLine.position",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderLine(EntityMixin, Base):
    __tablename__ = "order_lines"

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(500))
    quantity: Mapped[str] = mapped_column(String(100))

    order: Mapped[Order] = relationship(back_populates="lines")


class OrderReferenceCounter(Base):
    """Last reference number issued per Kigali year; row-locked while issuing."""

    __tablename__ = "order_reference_counters"

    year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_value: Mapped[int] = mapped_column(Integer)
