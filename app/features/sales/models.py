"""SQLAlchemy models owned by `sales`. See docs/specs/sales.md."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class PaymentMethod(StrEnum):
    CASH = "cash"
    MOBILE_MONEY = "mobile_money"
    BANK_TRANSFER = "bank_transfer"
    CHEQUE = "cheque"
    OTHER = "other"


class SaleCategory(EntityMixin, Base):
    """What kind of goods a sale was for (Fresh, Frozen, ...). Deactivated, never deleted."""

    __tablename__ = "sale_categories"

    name: Mapped[str] = mapped_column(String(60))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


# Names are unique ignoring case ("Frozen" and "frozen" are the same category).
Index("uq_sale_categories_name_lower", func.lower(SaleCategory.name), unique=True)


class Sale(EntityMixin, Base):
    """Money received: a payment for an order (`order_id`) or a one-off sale (no order)."""

    __tablename__ = "sales"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency = 'RWF'", name="currency_rwf"),
        CheckConstraint(
            "estimated_distance_km IS NULL"
            " OR (estimated_distance_km > 0 AND estimated_distance_km <= 5000)",
            name="distance_range",
        ),
    )

    sale_date: Mapped[date] = mapped_column(Date, index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"), index=True)
    # A client without an account: typed by staff, or copied from the order (2026-12-06).
    client_name: Mapped[str | None] = mapped_column(String(255))
    client_phone: Mapped[str | None] = mapped_column(String(30))
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sale_categories.id"), index=True
    )
    estimated_distance_km: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    origin: Mapped[str] = mapped_column(String(255))
    destination: Mapped[str] = mapped_column(String(255))
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RWF", server_default="RWF")
    payment_method: Mapped[PaymentMethod] = mapped_column(
        Enum(
            PaymentMethod,
            name="payment_method",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    payment_reference: Mapped[str | None] = mapped_column(String(100))
    # The money account it was received into (finance.md); null for sales from before finance.
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("money_accounts.id"), index=True
    )
    note: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    # Set when someone corrects the sale (owner decision 2026-12-02: wrong sales can be edited).
    edited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
