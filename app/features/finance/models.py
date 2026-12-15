"""SQLAlchemy models owned by `finance`. See docs/specs/finance.md."""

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
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin
from app.features.sales.models import PaymentMethod

MONEY = Numeric(14, 2)


def _enum[E: StrEnum](enum: type[E], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class AccountCategory(StrEnum):
    """Where the money sits."""

    CASH = "cash"
    MOBILE_MONEY = "mobile_money"
    DIGITAL_WALLET = "digital_wallet"
    BANK = "bank"


class MoneyAccount(EntityMixin, Base):
    """Where money sits: the cash box, the MoMo wallet, a bank account. Deleted only while no money
    has moved through it; otherwise switched off."""

    __tablename__ = "money_accounts"

    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(80))
    category: Mapped[AccountCategory] = mapped_column(_enum(AccountCategory, "account_category"))
    # How money moves in and out of it (the same choices as a sale's payment method).
    account_type: Mapped[PaymentMethod] = mapped_column(_enum(PaymentMethod, "account_type"))
    opening_balance: Mapped[Decimal] = mapped_column(MONEY, default=0, server_default="0")
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


Index("uq_money_accounts_name_lower", func.lower(MoneyAccount.name), unique=True)
Index("uq_money_accounts_code_lower", func.lower(MoneyAccount.code), unique=True)


class ExpenseCategory(EntityMixin, Base):
    __tablename__ = "expense_categories"

    name: Mapped[str] = mapped_column(String(60))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


Index("uq_expense_categories_name_lower", func.lower(ExpenseCategory.name), unique=True)


class _Cancellable:
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(String(500))


class ExpenseKind(StrEnum):
    """`expense`: paid at once through an account. `payable`: a bill paid later, in one or more
    payments, by its due date."""

    EXPENSE = "expense"
    PAYABLE = "payable"


class Expense(_Cancellable, EntityMixin, Base):
    """Money out: an expense or a payable. Money leaves through its `ExpensePayment`s."""

    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("amount_paid >= 0 AND amount_paid <= amount", name="paid_range"),
        CheckConstraint("due_date IS NULL OR due_date >= expense_date", name="due_after_date"),
        CheckConstraint("kind <> 'payable' OR due_date IS NOT NULL", name="payable_has_due_date"),
    )

    kind: Mapped[ExpenseKind] = mapped_column(_enum(ExpenseKind, "expense_kind"), index=True)
    expense_date: Mapped[date] = mapped_column(Date, index=True)
    due_date: Mapped[date | None] = mapped_column(Date, index=True)
    category_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("expense_categories.id"), index=True)
    # Merchant (expense) or payee (payable): typed, not a saved supplier (owner, 2026-12-14).
    payee: Mapped[str | None] = mapped_column(String(120))
    # The reason / what it was for.
    description: Mapped[str | None] = mapped_column(String(255))
    reference: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    amount_paid: Mapped[Decimal] = mapped_column(MONEY, default=0, server_default="0")
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"), index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    note: Mapped[str | None] = mapped_column(Text)
    # The receipt / invoice file, when there is one (`core.storage`, area "receipts"): ≤ 3 MB,
    # PDF, JPEG, PNG or WebP.
    receipt_key: Mapped[str | None] = mapped_column(String(64))
    receipt_name: Mapped[str | None] = mapped_column(String(255))
    receipt_type: Mapped[str | None] = mapped_column(String(50))
    receipt_size: Mapped[int | None] = mapped_column(Integer)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    edited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExpensePayment(_Cancellable, EntityMixin, Base):
    """Money out of an account for an expense or a payable."""

    __tablename__ = "expense_payments"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)

    expense_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("expenses.id"), index=True)
    payment_date: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("money_accounts.id"), index=True)
    reference: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class AccountTransfer(_Cancellable, EntityMixin, Base):
    """Money moved between two of Kulmax's own accounts."""

    __tablename__ = "account_transfers"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("from_account_id <> to_account_id", name="different_accounts"),
    )

    transfer_date: Mapped[date] = mapped_column(Date, index=True)
    from_account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("money_accounts.id"), index=True)
    to_account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("money_accounts.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    reference: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class FundsDirection(StrEnum):
    ADD = "add"
    WITHDRAW = "withdraw"


class AccountAdjustment(_Cancellable, EntityMixin, Base):
    """Money added to or withdrawn from an account that is not a sale, an expense or a transfer
    (the owner puts money in, cash taken out, a bank charge)."""

    __tablename__ = "account_adjustments"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("money_accounts.id"), index=True)
    adjustment_date: Mapped[date] = mapped_column(Date, index=True)
    direction: Mapped[FundsDirection] = mapped_column(_enum(FundsDirection, "funds_direction"))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    reference: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
