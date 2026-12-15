"""Pydantic request/response models for `finance`. See docs/specs/finance.md.

Amounts are JSON numbers (RWF).
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.features.finance.models import AccountCategory, ExpenseKind, FundsDirection
from app.features.sales.models import PaymentMethod


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


Amount = Annotated[float, Field(gt=0, le=10_000_000_000)]
Balance = Annotated[float, Field(ge=-10_000_000_000, le=10_000_000_000)]
Reference = Annotated[str | None, Field(max_length=100), AfterValidator(_strip_or_none)]
Note = Annotated[str | None, Field(max_length=2000), AfterValidator(_strip_or_none)]
Payee = Annotated[str | None, Field(max_length=120), AfterValidator(_strip_or_none)]
Description = Annotated[str | None, Field(max_length=255), AfterValidator(_strip_or_none)]
Code = Annotated[str | None, Field(max_length=20), AfterValidator(_strip_or_none)]
AccountName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

ExpenseStatus = Literal["unpaid", "partly_paid", "paid", "overdue", "cancelled"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CancelIn(_In):
    reason: Reason


# --- money accounts ------------------------------------------------------------------------------


class AccountCreate(_In):
    """`code` is made up (ACC-…) when left empty."""

    code: Code = None
    name: AccountName
    category: AccountCategory
    account_type: PaymentMethod
    opening_balance: Balance = 0
    description: Note = None


class AccountUpdate(_In):
    code: Code = None
    name: AccountName | None = None
    category: AccountCategory | None = None
    account_type: PaymentMethod | None = None
    opening_balance: Balance | None = None
    description: Note = None
    is_active: bool | None = None


class AccountRead(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    category: AccountCategory
    account_type: PaymentMethod
    opening_balance: float
    description: str | None
    is_active: bool
    money_in: float
    money_out: float
    balance: float
    created_at: datetime


class UnassignedSales(BaseModel):
    payment_method: PaymentMethod
    count: int
    amount: float


class AccountList(BaseModel):
    items: list[AccountRead]
    total_balance: float
    unassigned_sales: list[UnassignedSales]


class AssignSalesIn(_In):
    payment_method: PaymentMethod


class AssignSalesOut(BaseModel):
    assigned: int
    amount: float


class FundsIn(_In):
    """Add money to an account, or withdraw it (not a sale, an expense or a transfer)."""

    direction: FundsDirection
    amount: Amount
    adjustment_date: date
    reference: Reference = None
    note: Note = None


class AdjustmentRead(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    adjustment_date: date
    direction: FundsDirection
    amount: float
    reference: str | None
    note: str | None
    recorded_by_name: str
    cancelled_at: datetime | None
    cancel_reason: str | None
    created_at: datetime


TransactionKind = Literal[
    "sale", "expense", "payable_payment", "transfer_in", "transfer_out", "add", "withdraw"
]


class AccountTransaction(BaseModel):
    """One line of an account's statement, newest first, with the balance after it."""

    id: uuid.UUID
    kind: TransactionKind
    date: date
    account_id: uuid.UUID
    account_name: str
    description: str
    reference: str | None
    money_in: float
    money_out: float
    balance: float
    # What to open for this line: the sale, the expense / payable, the transfer or the adjustment.
    source_id: uuid.UUID
    # Only adjustments and transfers are cancelled from the statement.
    can_cancel: bool
    # Who recorded it: the sale, the expense payment, the transfer or the funds movement.
    recorded_by_name: str


class AccountTransactions(BaseModel):
    account: AccountRead
    items: list[AccountTransaction]
    total: int
    page: int
    limit: int
    # Totals of everything the filter matches (not just this page).
    money_in: float
    money_out: float


class TransactionPage(BaseModel):
    """Movements of every account, newest first, with totals for everything the filter matches."""

    items: list[AccountTransaction]
    total: int
    page: int
    limit: int
    money_in: float
    money_out: float


# --- categories ----------------------------------------------------------------------------------


class ExpenseCategoryRead(BaseModel):
    id: uuid.UUID
    name: str
    is_active: bool
    expenses_count: int


class ExpenseCategoryCreate(_In):
    name: CategoryName


class ExpenseCategoryUpdate(_In):
    name: CategoryName | None = None
    is_active: bool | None = None


# --- expenses and payables -----------------------------------------------------------------------


class ExpenseCreate(_In):
    """An expense (`kind: expense`, paid at once: `account_id` required) or a payable
    (`kind: payable`, paid later: `payee` and `due_date` required)."""

    kind: ExpenseKind
    expense_date: date
    due_date: date | None = None
    category_id: uuid.UUID
    payee: Payee = None
    description: Description = None
    reference: Reference = None
    amount: Amount
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    note: Note = None
    # Expense: the account it was paid through.
    account_id: uuid.UUID | None = None


class ExpenseUpdate(_In):
    """Only the fields sent change; null removes an optional field. An expense's account is
    changed by cancelling its payment and recording a new expense."""

    expense_date: date | None = None
    due_date: date | None = None
    category_id: uuid.UUID | None = None
    payee: Payee = None
    description: Description = None
    reference: Reference = None
    amount: Amount | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    note: Note = None


class PaymentCreate(_In):
    payment_date: date
    amount: Amount
    account_id: uuid.UUID
    reference: Reference = None
    note: Note = None


class PaymentRead(BaseModel):
    id: uuid.UUID
    expense_id: uuid.UUID
    payment_date: date
    amount: float
    account_id: uuid.UUID
    account_name: str
    reference: str | None
    note: str | None
    recorded_by_name: str
    cancelled_at: datetime | None
    cancelled_by_name: str | None
    cancel_reason: str | None
    created_at: datetime


class ReceiptInfo(BaseModel):
    """The receipt / invoice file attached to an expense or payable."""

    name: str
    content_type: str
    size: int


class ExpenseRead(BaseModel):
    id: uuid.UUID
    kind: ExpenseKind
    expense_date: date
    due_date: date | None
    category_id: uuid.UUID
    category_name: str
    payee: str | None
    description: str | None
    reference: str | None
    amount: float
    amount_paid: float
    balance: float
    status: ExpenseStatus
    # The account(s) it was paid through, e.g. "Cash box" (an expense has one).
    paid_through: str | None
    vehicle_id: uuid.UUID | None
    vehicle_plate: str | None
    order_id: uuid.UUID | None
    order_reference: str | None
    note: str | None
    receipt: ReceiptInfo | None
    recorded_by_name: str
    edited_at: datetime | None
    edited_by_name: str | None
    cancelled_at: datetime | None
    cancelled_by_name: str | None
    cancel_reason: str | None
    created_at: datetime


class ExpenseDetail(ExpenseRead):
    payments: list[PaymentRead]


class ExpensePage(BaseModel):
    """`Page[ExpenseRead]` plus totals for everything the filter matches."""

    items: list[ExpenseRead]
    total: int
    page: int
    limit: int
    total_amount: float
    total_paid: float
    total_balance: float


# --- transfers -----------------------------------------------------------------------------------


class TransferCreate(_In):
    transfer_date: date
    from_account_id: uuid.UUID
    to_account_id: uuid.UUID
    amount: Amount
    reference: Reference = None
    note: Note = None


class TransferRead(BaseModel):
    id: uuid.UUID
    transfer_date: date
    from_account_id: uuid.UUID
    from_account_name: str
    to_account_id: uuid.UUID
    to_account_name: str
    amount: float
    reference: str | None
    note: str | None
    recorded_by_name: str
    cancelled_at: datetime | None
    cancelled_by_name: str | None
    cancel_reason: str | None
    created_at: datetime


# --- summary (no profit: owner, 2026-12-14) ------------------------------------------------------


class CategoryTotal(BaseModel):
    category_id: uuid.UUID
    name: str
    amount: float
    count: int


class TruckSpending(BaseModel):
    vehicle_id: uuid.UUID | None
    plate: str | None
    amount: float
    count: int


class MonthSpending(BaseModel):
    month: str  # YYYY-MM
    spent: float
    paid_out: float


class DaySpending(BaseModel):
    date: date
    spent: float
    paid_out: float


class PayeeTotal(BaseModel):
    payee: str
    amount: float
    count: int


class DuePayable(BaseModel):
    id: uuid.UUID
    payee: str | None
    category_name: str
    due_date: date
    balance: float


class AgingBucket(BaseModel):
    key: Literal["not_due", "1_30", "31_60", "61_90", "over_90"]
    amount: float
    count: int


class Payables(BaseModel):
    owed: float
    overdue: float
    count: int
    aging: list[AgingBucket]


class AccountActivity(BaseModel):
    """An account's balance today, and what came in and went out of it during the period."""

    id: uuid.UUID
    name: str
    category: AccountCategory
    balance: float
    money_in: float
    money_out: float


class FinanceSummary(BaseModel):
    date_from: date
    date_to: date
    # Expenses and payables dated in the period (not cancelled).
    spent: float
    records: int
    # Money that left the accounts in the period: expense and payable payments.
    paid_out: float
    by_category: list[CategoryTotal]
    by_truck: list[TruckSpending]
    by_month: list[MonthSpending]
    # Days of the period with anything spent or paid, oldest first (charts group them by day, week
    # or month).
    by_day: list[DaySpending]
    top_payees: list[PayeeTotal]
    # Open payables due today or in the next 14 days, soonest first.
    due_soon: list[DuePayable]
    payables: Payables
    accounts: list[AccountActivity]
    cash_total: float
