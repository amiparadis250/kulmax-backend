"""Business rules for `finance`; the public interface of the feature. See docs/specs/finance.md.

Expenses and payables are one table (`expenses.kind`); money leaves through payments. An expense is
paid in full when recorded (one payment from the account it went through); a payable is paid later,
in one or more payments. `expenses.amount_paid` is the sum of the active payments, kept in step
here. Nothing is deleted except an account no money has moved through: records are cancelled with
a reason.
"""

import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage
from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, ConflictError, NotFoundError
from app.core.pagination import Page, PageParams
from app.core.time import business_today, utcnow
from app.features.finance import repository
from app.features.finance.models import (
    AccountAdjustment,
    AccountTransfer,
    Expense,
    ExpenseCategory,
    ExpenseKind,
    ExpensePayment,
    FundsDirection,
    MoneyAccount,
)
from app.features.finance.repository import ExpenseFilters
from app.features.finance.schemas import (
    AccountActivity,
    AccountCreate,
    AccountList,
    AccountRead,
    AccountTransaction,
    AccountTransactions,
    AccountUpdate,
    AdjustmentRead,
    AgingBucket,
    AssignSalesOut,
    CategoryTotal,
    DaySpending,
    DuePayable,
    ExpenseCategoryCreate,
    ExpenseCategoryRead,
    ExpenseCategoryUpdate,
    ExpenseCreate,
    ExpenseDetail,
    ExpensePage,
    ExpenseRead,
    ExpenseStatus,
    ExpenseUpdate,
    FinanceSummary,
    FundsIn,
    MonthSpending,
    Payables,
    PayeeTotal,
    PaymentCreate,
    PaymentRead,
    ReceiptInfo,
    TransactionKind,
    TransactionPage,
    TransferCreate,
    TransferRead,
    TruckSpending,
    UnassignedSales,
)
from app.features.orders import service as orders_service
from app.features.sales import service as sales_service
from app.features.sales.models import PaymentMethod
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service

ZERO = Decimal(0)


def _fields(fields: dict[str, str]) -> BusinessRuleError:
    return BusinessRuleError(
        "Request validation failed", code="validation_error", details={"fields": fields}
    )


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


def _not_future(day: date | None, name: str) -> None:
    if day is not None and day > business_today():
        raise _fields({name: "Cannot be in the future"})


def _no_nulls(changes: dict[str, object], required: Sequence[str]) -> None:
    nulls = {k: "Cannot be empty" for k in required if k in changes and changes[k] is None}
    if nulls:
        raise _fields(nulls)


def _already_cancelled(what: str) -> ConflictError:
    return ConflictError(f"This {what} is already cancelled", code="already_cancelled")


def _cancel(
    record: Expense | ExpensePayment | AccountTransfer | AccountAdjustment,
    user: CurrentUser,
    reason: str,
) -> None:
    record.cancelled_at = utcnow()
    record.cancelled_by = user.id
    record.cancel_reason = reason


# --- money accounts ------------------------------------------------------------------------------


async def account_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Account names for other features (sales shows where a sale was received)."""
    return await repository.account_names(session, ids)


async def ensure_account_selectable(
    session: AsyncSession, account_id: uuid.UUID, *, field: str = "account_id"
) -> MoneyAccount:
    account = await repository.get_account(session, account_id)
    if account is None or not account.is_active:
        raise _fields({field: "Choose a money account that is in use"})
    return account


async def _get_account(session: AsyncSession, account_id: uuid.UUID) -> MoneyAccount:
    account = await repository.get_account(session, account_id)
    if account is None:
        raise NotFoundError("Money account not found")
    return account


Flows = tuple[dict[uuid.UUID, Decimal], dict[uuid.UUID, Decimal]]


async def _flows(session: AsyncSession) -> Flows:
    """(money in, money out) per account: sales, transfers in and funds added; payments, transfers
    out and funds withdrawn."""
    sales_in = await sales_service.totals_by_account(session)
    paid_out = await repository.payments_out_by_account(session)
    moved_in, moved_out = await repository.transfers_by_account(session)
    added, withdrawn = await repository.adjustments_by_account(session)
    ids = (
        set(sales_in) | set(paid_out) | set(moved_in) | set(moved_out) | set(added) | set(withdrawn)
    )
    money_in = {i: sales_in.get(i, ZERO) + moved_in.get(i, ZERO) + added.get(i, ZERO) for i in ids}
    money_out = {
        i: paid_out.get(i, ZERO) + moved_out.get(i, ZERO) + withdrawn.get(i, ZERO) for i in ids
    }
    return money_in, money_out


def _account_read(account: MoneyAccount, flows: Flows) -> AccountRead:
    got = flows[0].get(account.id, ZERO)
    spent = flows[1].get(account.id, ZERO)
    return AccountRead(
        id=account.id,
        code=account.code,
        name=account.name,
        category=account.category,
        account_type=account.account_type,
        opening_balance=float(account.opening_balance),
        description=account.description,
        is_active=account.is_active,
        money_in=float(got),
        money_out=float(spent),
        balance=float(account.opening_balance + got - spent),
        created_at=account.created_at,
    )


async def _one_account_read(session: AsyncSession, account: MoneyAccount) -> AccountRead:
    return _account_read(account, await _flows(session))


async def list_accounts(session: AsyncSession, *, include_inactive: bool = False) -> AccountList:
    accounts = await repository.list_accounts(session, include_inactive=include_inactive)
    flows = await _flows(session)
    items = [_account_read(a, flows) for a in accounts]
    unassigned = await sales_service.unassigned_by_method(session)
    return AccountList(
        items=items,
        total_balance=sum((i.balance for i in items if i.is_active), 0.0),
        unassigned_sales=[
            UnassignedSales(payment_method=m, count=n, amount=float(a)) for m, n, a in unassigned
        ],
    )


async def _check_account_unique(
    session: AsyncSession,
    *,
    name: str | None,
    code: str | None,
    other_than: uuid.UUID | None = None,
) -> None:
    if name is not None and await repository.account_with(
        session, name=name, other_than=other_than
    ):
        raise ConflictError(
            f"There is already an account called “{name}”",
            code="account_exists",
            details={"fields": {"name": "This name is already used"}},
        )
    if code is not None and await repository.account_with(
        session, code=code, other_than=other_than
    ):
        raise ConflictError(
            f"The code “{code}” is already used",
            code="account_code_exists",
            details={"fields": {"code": "This code is already used"}},
        )


async def _new_code(session: AsyncSession) -> str:
    while True:
        code = f"ACC-{secrets.token_hex(4).upper()}"
        if await repository.account_with(session, code=code) is None:
            return code


async def create_account(session: AsyncSession, data: AccountCreate) -> AccountRead:
    await _check_account_unique(session, name=data.name, code=data.code)
    account = MoneyAccount(
        code=data.code or await _new_code(session),
        name=data.name,
        category=data.category,
        account_type=data.account_type,
        opening_balance=_money(data.opening_balance),
        description=data.description,
        is_active=True,
    )
    session.add(account)
    await session.commit()
    return await _one_account_read(session, account)


async def update_account(
    session: AsyncSession, account_id: uuid.UUID, data: AccountUpdate
) -> AccountRead:
    account = await _get_account(session, account_id)
    changes = data.model_dump(exclude_unset=True)
    _no_nulls(changes, ("code", "name", "category", "account_type", "opening_balance", "is_active"))
    await _check_account_unique(
        session, name=changes.get("name"), code=changes.get("code"), other_than=account.id
    )
    for name in ("code", "name", "category", "account_type", "description", "is_active"):
        if name in changes:
            setattr(account, name, changes[name])
    if "opening_balance" in changes:
        account.opening_balance = _money(changes["opening_balance"])
    await session.commit()
    return await _one_account_read(session, account)


async def delete_account(session: AsyncSession, account_id: uuid.UUID) -> None:
    """Only an account no money has moved through (a mistake); otherwise switch it off."""
    account = await _get_account(session, account_id)
    if await sales_service.has_sales_in(session, account.id) or await repository.account_is_used(
        session, account.id
    ):
        raise ConflictError(
            "Money has moved through this account: switch it off instead of deleting it",
            code="account_in_use",
        )
    await repository.delete_account(session, account)
    await session.commit()


async def assign_sales(
    session: AsyncSession, account_id: uuid.UUID, method: PaymentMethod
) -> AssignSalesOut:
    """Every sale of `method` with no account goes into this account (sales from before finance)."""
    account = await _get_account(session, account_id)
    if not account.is_active:
        raise BusinessRuleError("This account is no longer in use", code="account_inactive")
    count, amount = await sales_service.assign_account(session, method, account.id)
    await session.commit()
    return AssignSalesOut(assigned=count, amount=float(amount))


# --- funds added / withdrawn ---------------------------------------------------------------------


async def _adjustment_read(session: AsyncSession, adjustment: AccountAdjustment) -> AdjustmentRead:
    names = await users_service.names_by_ids(session, {adjustment.recorded_by})
    accounts = await repository.account_names(session, {adjustment.account_id})
    return AdjustmentRead(
        id=adjustment.id,
        account_id=adjustment.account_id,
        account_name=accounts.get(adjustment.account_id, "—"),
        adjustment_date=adjustment.adjustment_date,
        direction=adjustment.direction,
        amount=float(adjustment.amount),
        reference=adjustment.reference,
        note=adjustment.note,
        recorded_by_name=names.get(adjustment.recorded_by, "—"),
        cancelled_at=adjustment.cancelled_at,
        cancel_reason=adjustment.cancel_reason,
        created_at=adjustment.created_at,
    )


async def move_funds(
    session: AsyncSession, user: CurrentUser, account_id: uuid.UUID, data: FundsIn
) -> AdjustmentRead:
    account = await _get_account(session, account_id)
    if not account.is_active:
        raise BusinessRuleError("This account is no longer in use", code="account_inactive")
    _not_future(data.adjustment_date, "adjustment_date")
    adjustment = AccountAdjustment(
        account_id=account.id,
        adjustment_date=data.adjustment_date,
        direction=data.direction,
        amount=_money(data.amount),
        reference=data.reference,
        note=data.note,
        recorded_by=user.id,
    )
    session.add(adjustment)
    await session.commit()
    return await _adjustment_read(session, adjustment)


async def cancel_adjustment(
    session: AsyncSession, user: CurrentUser, adjustment_id: uuid.UUID, reason: str
) -> AdjustmentRead:
    adjustment = await repository.get_adjustment(session, adjustment_id, lock=True)
    if adjustment is None:
        raise NotFoundError("Funds movement not found")
    if adjustment.cancelled_at is not None:
        raise _already_cancelled("funds movement")
    _cancel(adjustment, user, reason)
    await session.commit()
    return await _adjustment_read(session, adjustment)


# --- account statement ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Line:
    id: uuid.UUID
    kind: TransactionKind
    day: date
    created_at: datetime
    description: str
    reference: str | None
    money_in: Decimal
    money_out: Decimal
    source_id: uuid.UUID
    can_cancel: bool
    by: uuid.UUID


async def _account_lines(session: AsyncSession, account: MoneyAccount) -> list[_Line]:
    """Every active movement of one account: sales received, expense and payable payments,
    transfers in and out, funds added and withdrawn."""
    lines: list[_Line] = []
    for sale in await sales_service.received_into(session, account.id):
        lines.append(
            _Line(
                sale.id,
                "sale",
                sale.sale_date,
                sale.created_at,
                sale.label,
                sale.reference,
                sale.amount,
                ZERO,
                sale.id,
                False,
                sale.recorded_by,
            )
        )
    for payment, expense in await repository.payments_from(session, account.id):
        what = expense.payee or expense.description or "Expense"
        kind: TransactionKind = (
            "expense" if expense.kind == ExpenseKind.EXPENSE else "payable_payment"
        )
        label = what if kind == "expense" else f"Payment: {what}"
        if payment.note and kind != "expense":
            label += f" · {payment.note}"
        lines.append(
            _Line(
                payment.id,
                kind,
                payment.payment_date,
                payment.created_at,
                label,
                payment.reference or expense.reference,
                ZERO,
                payment.amount,
                expense.id,
                False,
                payment.recorded_by,
            )
        )
    transfers = await repository.transfers_of(session, account.id)
    names = await repository.account_names(
        session, {t.from_account_id for t in transfers} | {t.to_account_id for t in transfers}
    )
    for t in transfers:
        incoming = t.to_account_id == account.id
        other = names.get(t.from_account_id if incoming else t.to_account_id, "another account")
        lines.append(
            _Line(
                t.id,
                "transfer_in" if incoming else "transfer_out",
                t.transfer_date,
                t.created_at,
                (f"Transfer from {other}" if incoming else f"Transfer to {other}")
                + (f" · {t.note}" if t.note else ""),
                t.reference,
                t.amount if incoming else ZERO,
                ZERO if incoming else t.amount,
                t.id,
                True,
                t.recorded_by,
            )
        )
    for a in await repository.adjustments_of(session, account.id):
        add = a.direction == FundsDirection.ADD
        lines.append(
            _Line(
                a.id,
                "add" if add else "withdraw",
                a.adjustment_date,
                a.created_at,
                a.note or ("Funds added" if add else "Funds withdrawn"),
                a.reference,
                a.amount if add else ZERO,
                ZERO if add else a.amount,
                a.id,
                True,
                a.recorded_by,
            )
        )
    return lines


@dataclass(frozen=True)
class TransactionFilters:
    date_from: date | None = None
    date_to: date | None = None
    kinds: tuple[str, ...] = ()
    direction: str | None = None  # "in" | "out"
    q: str | None = None


def _matches(row: AccountTransaction, f: TransactionFilters) -> bool:
    if f.date_from is not None and row.date < f.date_from:
        return False
    if f.date_to is not None and row.date > f.date_to:
        return False
    if f.kinds and row.kind not in f.kinds:
        return False
    if f.direction == "in" and not row.money_in:
        return False
    if f.direction == "out" and not row.money_out:
        return False
    if f.q:
        text = " ".join(
            [row.description, row.reference or "", row.recorded_by_name, row.account_name]
        ).lower()
        if f.q.lower() not in text:
            return False
    return True


async def _statement(
    session: AsyncSession, account: MoneyAccount
) -> list[tuple[AccountTransaction, datetime]]:
    """The account's lines oldest first, each with the balance after it (from the opening
    balance), and when it was recorded (to order lines of the same day)."""
    lines = await _account_lines(session, account)
    lines.sort(key=lambda line: (line.day, line.created_at))
    who = await users_service.names_by_ids(session, {line.by for line in lines})
    balance = account.opening_balance
    rows: list[tuple[AccountTransaction, datetime]] = []
    for line in lines:
        balance += line.money_in - line.money_out
        rows.append(
            (
                AccountTransaction(
                    id=line.id,
                    kind=line.kind,
                    date=line.day,
                    account_id=account.id,
                    account_name=account.name,
                    description=line.description,
                    reference=line.reference,
                    money_in=float(line.money_in),
                    money_out=float(line.money_out),
                    balance=float(balance),
                    source_id=line.source_id,
                    can_cancel=line.can_cancel,
                    recorded_by_name=who.get(line.by, "—"),
                ),
                line.created_at,
            )
        )
    return rows


def _page_of(
    rows: list[tuple[AccountTransaction, datetime]], f: TransactionFilters, params: PageParams
) -> tuple[list[AccountTransaction], int, float, float]:
    """Filter, newest first, one page, and the totals of everything the filter matches."""
    kept = [(row, at) for row, at in rows if _matches(row, f)]
    kept.sort(key=lambda pair: (pair[0].date, pair[1]), reverse=True)
    items = [row for row, _ in kept]
    money_in = sum((row.money_in for row in items), 0.0)
    money_out = sum((row.money_out for row in items), 0.0)
    return items[params.offset : params.offset + params.limit], len(items), money_in, money_out


async def account_transactions(
    session: AsyncSession,
    account_id: uuid.UUID,
    params: PageParams,
    filters: TransactionFilters | None = None,
) -> AccountTransactions:
    """One account's statement: every active movement, newest first, each with the balance
    after it (starting from the opening balance), filtered by date, type, direction or text."""
    account = await _get_account(session, account_id)
    items, total, money_in, money_out = _page_of(
        await _statement(session, account), filters or TransactionFilters(), params
    )
    return AccountTransactions(
        account=await _one_account_read(session, account),
        items=items,
        total=total,
        page=params.page,
        limit=params.limit,
        money_in=money_in,
        money_out=money_out,
    )


async def list_transactions(
    session: AsyncSession,
    params: PageParams,
    filters: TransactionFilters,
    account_id: uuid.UUID | None = None,
) -> TransactionPage:
    """Every movement of every account (or one), newest first. Each line keeps its own account's
    running balance; a transfer shows twice (out of one account, into the other)."""
    if account_id is not None:
        accounts: Sequence[MoneyAccount] = [await _get_account(session, account_id)]
    else:
        accounts = await repository.list_accounts(session, include_inactive=True)
    rows: list[tuple[AccountTransaction, datetime]] = []
    for account in accounts:
        rows.extend(await _statement(session, account))
    items, total, money_in, money_out = _page_of(rows, filters, params)
    return TransactionPage(
        items=items,
        total=total,
        page=params.page,
        limit=params.limit,
        money_in=money_in,
        money_out=money_out,
    )


# --- categories ----------------------------------------------------------------------------------


def _category_read(category: ExpenseCategory, count: int) -> ExpenseCategoryRead:
    return ExpenseCategoryRead(
        id=category.id, name=category.name, is_active=category.is_active, expenses_count=count
    )


async def list_categories(
    session: AsyncSession, *, include_inactive: bool = False
) -> list[ExpenseCategoryRead]:
    rows = await repository.list_categories(session, include_inactive=include_inactive)
    return [_category_read(c, n) for c, n in rows]


async def _ensure_category_name_free(
    session: AsyncSession, name: str, other_than: uuid.UUID | None = None
) -> None:
    if await repository.category_named(session, name, other_than) is not None:
        raise ConflictError(
            f"There is already a category called “{name}”",
            code="category_exists",
            details={"fields": {"name": "This name is already used"}},
        )


async def create_category(
    session: AsyncSession, data: ExpenseCategoryCreate
) -> ExpenseCategoryRead:
    await _ensure_category_name_free(session, data.name)
    category = ExpenseCategory(name=data.name, is_active=True)
    session.add(category)
    await session.commit()
    return _category_read(category, 0)


async def update_category(
    session: AsyncSession, category_id: uuid.UUID, data: ExpenseCategoryUpdate
) -> ExpenseCategoryRead:
    category = await repository.get_category(session, category_id)
    if category is None:
        raise NotFoundError("Category not found")
    changes = data.model_dump(exclude_unset=True)
    _no_nulls(changes, ("name", "is_active"))
    if "name" in changes:
        await _ensure_category_name_free(session, changes["name"], other_than=category.id)
        category.name = changes["name"]
    if "is_active" in changes:
        category.is_active = changes["is_active"]
    await session.commit()
    return _category_read(category, await repository.category_count(session, category.id))


async def _check_category(
    session: AsyncSession, category_id: uuid.UUID, *, keep: uuid.UUID | None = None
) -> None:
    category = await repository.get_category(session, category_id)
    if category is None or (not category.is_active and category_id != keep):
        raise _fields({"category_id": "Choose a category that is in use"})


# --- expenses and payables: views ----------------------------------------------------------------


def _due(expense_date: date, due_date: date | None) -> date:
    """A bill without a due date is due on its own date (finance.md)."""
    return due_date or expense_date


def expense_status(expense: Expense, today: date) -> ExpenseStatus:
    if expense.cancelled_at is not None:
        return "cancelled"
    if expense.amount_paid >= expense.amount:
        return "paid"
    if _due(expense.expense_date, expense.due_date) < today:
        return "overdue"
    return "partly_paid" if expense.amount_paid > 0 else "unpaid"


async def _expense_reads(session: AsyncSession, expenses: Sequence[Expense]) -> list[ExpenseRead]:
    categories = await repository.category_names(session, {e.category_id for e in expenses})
    plates = await vehicles_service.plates_by_ids(
        session, {e.vehicle_id for e in expenses if e.vehicle_id}
    )
    refs = await orders_service.references_by_ids(
        session, {e.order_id for e in expenses if e.order_id}
    )
    through = await repository.paid_through(session, {e.id for e in expenses})
    accounts = await repository.account_names(session, {a for ids in through.values() for a in ids})
    users = {e.recorded_by for e in expenses}
    users |= {e.edited_by for e in expenses if e.edited_by}
    users |= {e.cancelled_by for e in expenses if e.cancelled_by}
    names = await users_service.names_by_ids(session, users)
    today = business_today()
    return [
        ExpenseRead(
            id=e.id,
            kind=e.kind,
            expense_date=e.expense_date,
            due_date=e.due_date,
            category_id=e.category_id,
            category_name=categories.get(e.category_id, "—"),
            payee=e.payee,
            description=e.description,
            reference=e.reference,
            amount=float(e.amount),
            amount_paid=float(e.amount_paid),
            balance=float(e.amount - e.amount_paid) if e.cancelled_at is None else 0.0,
            status=expense_status(e, today),
            paid_through=", ".join(accounts.get(a, "—") for a in through.get(e.id, [])) or None,
            vehicle_id=e.vehicle_id,
            vehicle_plate=plates.get(e.vehicle_id) if e.vehicle_id else None,
            order_id=e.order_id,
            order_reference=refs.get(e.order_id) if e.order_id else None,
            note=e.note,
            receipt=ReceiptInfo(
                name=e.receipt_name or "receipt",
                content_type=e.receipt_type or "application/octet-stream",
                size=e.receipt_size or 0,
            )
            if e.receipt_key
            else None,
            recorded_by_name=names.get(e.recorded_by, "—"),
            edited_at=e.edited_at,
            edited_by_name=names.get(e.edited_by) if e.edited_by else None,
            cancelled_at=e.cancelled_at,
            cancelled_by_name=names.get(e.cancelled_by) if e.cancelled_by else None,
            cancel_reason=e.cancel_reason,
            created_at=e.created_at,
        )
        for e in expenses
    ]


async def _payment_reads(
    session: AsyncSession, payments: Sequence[ExpensePayment]
) -> list[PaymentRead]:
    accounts = await repository.account_names(session, {p.account_id for p in payments})
    names = await users_service.names_by_ids(
        session,
        {p.recorded_by for p in payments} | {p.cancelled_by for p in payments if p.cancelled_by},
    )
    return [
        PaymentRead(
            id=p.id,
            expense_id=p.expense_id,
            payment_date=p.payment_date,
            amount=float(p.amount),
            account_id=p.account_id,
            account_name=accounts.get(p.account_id, "—"),
            reference=p.reference,
            note=p.note,
            recorded_by_name=names.get(p.recorded_by, "—"),
            cancelled_at=p.cancelled_at,
            cancelled_by_name=names.get(p.cancelled_by) if p.cancelled_by else None,
            cancel_reason=p.cancel_reason,
            created_at=p.created_at,
        )
        for p in payments
    ]


async def _get_expense(
    session: AsyncSession, expense_id: uuid.UUID, *, lock: bool = False
) -> Expense:
    expense = await repository.get_expense(session, expense_id, lock=lock)
    if expense is None:
        raise NotFoundError("Expense not found")
    return expense


async def get_expense(session: AsyncSession, expense_id: uuid.UUID) -> ExpenseDetail:
    expense = await _get_expense(session, expense_id)
    read = (await _expense_reads(session, [expense]))[0]
    payments = await _payment_reads(session, await repository.payments_of(session, expense.id))
    return ExpenseDetail(**read.model_dump(), payments=payments)


async def list_expenses(
    session: AsyncSession, params: PageParams, filters: ExpenseFilters
) -> ExpensePage:
    expenses, total, amount, paid, balance = await repository.list_expenses(
        session, filters, offset=params.offset, limit=params.limit
    )
    return ExpensePage(
        items=await _expense_reads(session, expenses),
        total=total,
        page=params.page,
        limit=params.limit,
        total_amount=float(amount),
        total_paid=float(paid),
        total_balance=float(balance),
    )


# --- expenses and payables: writing --------------------------------------------------------------


async def _resolve_links(
    session: AsyncSession, order_id: uuid.UUID | None, vehicle_id: uuid.UUID | None
) -> uuid.UUID | None:
    """The order must exist; the truck must be in use. With an order and no truck, the order's
    truck. Returns the truck."""
    if order_id is not None:
        try:
            order = await orders_service.get_order(session, order_id)
        except NotFoundError:
            raise _fields({"order_id": "This order does not exist"}) from None
        vehicle_id = vehicle_id or order.vehicle_id
    if vehicle_id is not None:
        try:
            await vehicles_service.ensure_vehicle_selectable(session, vehicle_id)
        except NotFoundError:
            raise _fields({"vehicle_id": "This truck does not exist"}) from None
    return vehicle_id


def _check_due(kind: ExpenseKind, expense_date: date, due_date: date | None) -> None:
    if kind == ExpenseKind.PAYABLE and due_date is None:
        raise _fields({"due_date": "When must it be paid?"})
    if due_date is not None and due_date < expense_date:
        raise _fields({"due_date": "The due date cannot be before the date"})


async def create_expense(
    session: AsyncSession, user: CurrentUser, data: ExpenseCreate
) -> ExpenseDetail:
    _not_future(data.expense_date, "expense_date")
    payable = data.kind == ExpenseKind.PAYABLE
    _check_due(data.kind, data.expense_date, data.due_date)
    if payable and data.payee is None:
        raise _fields({"payee": "Who must be paid?"})
    if not payable:
        if data.account_id is None:
            raise _fields({"account_id": "Which account was it paid through?"})
        await ensure_account_selectable(session, data.account_id)
    elif data.account_id is not None:
        raise _fields({"account_id": "A payable is paid later: record a payment on it"})
    await _check_category(session, data.category_id)
    vehicle_id = await _resolve_links(session, data.order_id, data.vehicle_id)
    amount = _money(data.amount)
    expense = Expense(
        kind=data.kind,
        expense_date=data.expense_date,
        due_date=data.due_date if payable else None,
        category_id=data.category_id,
        payee=data.payee,
        description=data.description,
        reference=data.reference,
        amount=amount,
        amount_paid=ZERO,
        vehicle_id=vehicle_id,
        order_id=data.order_id,
        note=data.note,
        recorded_by=user.id,
    )
    session.add(expense)
    await session.flush()
    if not payable and data.account_id is not None:
        session.add(
            ExpensePayment(
                expense_id=expense.id,
                payment_date=data.expense_date,
                amount=amount,
                account_id=data.account_id,
                reference=data.reference,
                recorded_by=user.id,
            )
        )
        expense.amount_paid = amount
    await session.commit()
    return await get_expense(session, expense.id)


async def update_expense(
    session: AsyncSession, user: CurrentUser, expense_id: uuid.UUID, data: ExpenseUpdate
) -> ExpenseDetail:
    expense = await _get_expense(session, expense_id, lock=True)
    if expense.cancelled_at is not None:
        raise BusinessRuleError("A cancelled record cannot be changed", code="expense_cancelled")
    changes = data.model_dump(exclude_unset=True)
    _no_nulls(changes, ("expense_date", "category_id", "amount"))
    payable = expense.kind == ExpenseKind.PAYABLE
    if payable and "payee" in changes and changes["payee"] is None:
        raise _fields({"payee": "Who must be paid?"})

    expense_date = changes.get("expense_date", expense.expense_date)
    _not_future(expense_date, "expense_date")
    first_paid = await repository.first_active_payment_date(session, expense.id)
    if first_paid is not None and expense_date > first_paid:
        raise _fields({"expense_date": "It cannot be after the first payment"})
    due_date = changes.get("due_date", expense.due_date) if payable else None
    _check_due(expense.kind, expense_date, due_date)

    if "amount" in changes:
        amount = _money(changes["amount"])
        if not payable and amount != expense.amount:
            # An expense was paid in full: its payment follows the new amount.
            payments = [
                p
                for p in await repository.payments_of(session, expense.id)
                if p.cancelled_at is None
            ]
            if len(payments) == 1:
                payments[0].amount = amount
                expense.amount_paid = amount
        elif amount < expense.amount_paid:
            raise BusinessRuleError(
                "The amount cannot be less than what is already paid",
                code="amount_below_paid",
                details={"fields": {"amount": f"At least {expense.amount_paid:,.0f} (paid)"}},
            )
        expense.amount = amount
    if "category_id" in changes:
        await _check_category(session, changes["category_id"], keep=expense.category_id)
    if "order_id" in changes or "vehicle_id" in changes:
        order_id = changes.get("order_id", expense.order_id)
        vehicle_id = changes.get("vehicle_id", expense.vehicle_id)
        if (order_id, vehicle_id) != (expense.order_id, expense.vehicle_id):
            expense.vehicle_id = await _resolve_links(session, order_id, vehicle_id)
            expense.order_id = order_id
    for name in ("expense_date", "category_id", "payee", "description", "reference", "note"):
        if name in changes:
            setattr(expense, name, changes[name])
    expense.due_date = due_date
    if not payable and "expense_date" in changes:
        for p in await repository.payments_of(session, expense.id):
            if p.cancelled_at is None:
                p.payment_date = expense.expense_date
    expense.edited_by = user.id
    expense.edited_at = utcnow()
    await session.commit()
    return await get_expense(session, expense.id)


async def cancel_expense(
    session: AsyncSession, user: CurrentUser, expense_id: uuid.UUID, reason: str
) -> ExpenseDetail:
    """An expense is cancelled with its payment (the money goes back to the account). A payable
    with payments: cancel those first."""
    expense = await _get_expense(session, expense_id, lock=True)
    if expense.cancelled_at is not None:
        raise _already_cancelled("record")
    active = [
        p for p in await repository.payments_of(session, expense.id) if p.cancelled_at is None
    ]
    if active and expense.kind == ExpenseKind.PAYABLE:
        raise BusinessRuleError(
            "Cancel its payments first: money already left an account for it",
            code="has_payments",
        )
    for payment in active:
        _cancel(payment, user, reason)
    expense.amount_paid = ZERO
    _cancel(expense, user, reason)
    await session.commit()
    return await get_expense(session, expense.id)


async def add_payment(
    session: AsyncSession, user: CurrentUser, expense_id: uuid.UUID, data: PaymentCreate
) -> ExpenseDetail:
    expense = await _get_expense(session, expense_id, lock=True)
    if expense.cancelled_at is not None:
        raise BusinessRuleError("This record is cancelled", code="expense_cancelled")
    if expense.kind != ExpenseKind.PAYABLE:
        raise BusinessRuleError("An expense is paid when it is recorded", code="not_payable")
    _not_future(data.payment_date, "payment_date")
    if data.payment_date < expense.expense_date:
        raise _fields({"payment_date": "It cannot be before the payable's date"})
    await ensure_account_selectable(session, data.account_id)
    amount = _money(data.amount)
    balance = expense.amount - expense.amount_paid
    if amount > balance:
        raise BusinessRuleError(
            "This is more than what is still owed",
            code="overpayment",
            details={"fields": {"amount": f"At most {balance:,.0f}"}},
        )
    session.add(
        ExpensePayment(
            expense_id=expense.id,
            payment_date=data.payment_date,
            amount=amount,
            account_id=data.account_id,
            reference=data.reference,
            note=data.note,
            recorded_by=user.id,
        )
    )
    expense.amount_paid += amount
    await session.commit()
    return await get_expense(session, expense.id)


async def cancel_payment(
    session: AsyncSession, user: CurrentUser, payment_id: uuid.UUID, reason: str
) -> ExpenseDetail:
    payment = await repository.get_payment(session, payment_id, lock=True)
    if payment is None:
        raise NotFoundError("Payment not found")
    if payment.cancelled_at is not None:
        raise _already_cancelled("payment")
    expense = await _get_expense(session, payment.expense_id, lock=True)
    if expense.kind == ExpenseKind.EXPENSE:
        raise BusinessRuleError(
            "Cancel the expense itself: its payment goes with it", code="cancel_the_expense"
        )
    _cancel(payment, user, reason)
    expense.amount_paid -= payment.amount
    await session.commit()
    return await get_expense(session, expense.id)


# --- transfers -----------------------------------------------------------------------------------


async def _transfer_reads(
    session: AsyncSession, transfers: Sequence[AccountTransfer]
) -> list[TransferRead]:
    accounts = await repository.account_names(
        session, {t.from_account_id for t in transfers} | {t.to_account_id for t in transfers}
    )
    names = await users_service.names_by_ids(
        session,
        {t.recorded_by for t in transfers} | {t.cancelled_by for t in transfers if t.cancelled_by},
    )
    return [
        TransferRead(
            id=t.id,
            transfer_date=t.transfer_date,
            from_account_id=t.from_account_id,
            from_account_name=accounts.get(t.from_account_id, "—"),
            to_account_id=t.to_account_id,
            to_account_name=accounts.get(t.to_account_id, "—"),
            amount=float(t.amount),
            reference=t.reference,
            note=t.note,
            recorded_by_name=names.get(t.recorded_by, "—"),
            cancelled_at=t.cancelled_at,
            cancelled_by_name=names.get(t.cancelled_by) if t.cancelled_by else None,
            cancel_reason=t.cancel_reason,
            created_at=t.created_at,
        )
        for t in transfers
    ]


async def list_transfers(
    session: AsyncSession,
    params: PageParams,
    *,
    date_from: date | None,
    date_to: date | None,
    account_id: uuid.UUID | None,
) -> Page[TransferRead]:
    transfers, total = await repository.list_transfers(
        session,
        date_from=date_from,
        date_to=date_to,
        account_id=account_id,
        offset=params.offset,
        limit=params.limit,
    )
    return Page(
        items=await _transfer_reads(session, transfers),
        total=total,
        page=params.page,
        limit=params.limit,
    )


async def create_transfer(
    session: AsyncSession, user: CurrentUser, data: TransferCreate
) -> TransferRead:
    _not_future(data.transfer_date, "transfer_date")
    if data.from_account_id == data.to_account_id:
        raise _fields({"to_account_id": "Choose a different account"})
    await ensure_account_selectable(session, data.from_account_id, field="from_account_id")
    await ensure_account_selectable(session, data.to_account_id, field="to_account_id")
    transfer = AccountTransfer(
        transfer_date=data.transfer_date,
        from_account_id=data.from_account_id,
        to_account_id=data.to_account_id,
        amount=_money(data.amount),
        reference=data.reference,
        note=data.note,
        recorded_by=user.id,
    )
    session.add(transfer)
    await session.commit()
    return (await _transfer_reads(session, [transfer]))[0]


async def cancel_transfer(
    session: AsyncSession, user: CurrentUser, transfer_id: uuid.UUID, reason: str
) -> TransferRead:
    transfer = await repository.get_transfer(session, transfer_id, lock=True)
    if transfer is None:
        raise NotFoundError("Transfer not found")
    if transfer.cancelled_at is not None:
        raise _already_cancelled("transfer")
    _cancel(transfer, user, reason)
    await session.commit()
    return (await _transfer_reads(session, [transfer]))[0]


# --- summary -------------------------------------------------------------------------------------

AGING = (("not_due", None, 0), ("1_30", 1, 30), ("31_60", 31, 60), ("61_90", 61, 90))


def _aging_key(days_late: int) -> str:
    for key, low, high in AGING:
        if (low is None and days_late <= high) or (low is not None and low <= days_late <= high):
            return key
    return "over_90"


async def summary(session: AsyncSession, date_from: date, date_to: date) -> FinanceSummary:
    """Money out for the period (no profit: owner, 2026-12-14): what was spent and paid out, where
    it went, per truck and payee, what is owed and due soon, and each account's activity."""
    if date_from > date_to:
        raise _fields({"from": "Must be on or before `to`"})

    categories = await repository.expenses_by_category(session, date_from, date_to)
    category_names = await repository.category_names(session, {c for c, _, _ in categories})
    spent = sum((a for _, a, _ in categories), ZERO)

    trucks = await repository.expenses_by_vehicle(session, date_from, date_to)
    plates = await vehicles_service.plates_by_ids(session, {t for t, _, _ in trucks if t})
    by_truck = sorted(
        (
            TruckSpending(
                vehicle_id=t, plate=plates.get(t) if t else None, amount=float(a), count=n
            )
            for t, a, n in trucks
        ),
        key=lambda row: (row.vehicle_id is None, -row.amount),
    )

    spent_by_month = await repository.spent_by_month(session, date_from, date_to)
    paid_by_month = await repository.paid_by_month(session, date_from, date_to)
    by_month = [
        MonthSpending(
            month=m,
            spent=float(spent_by_month.get(m, ZERO)),
            paid_out=float(paid_by_month.get(m, ZERO)),
        )
        for m in sorted(set(spent_by_month) | set(paid_by_month))
    ]

    spent_by_day = await repository.spent_by_day(session, date_from, date_to)
    paid_by_day = await repository.paid_by_day(session, date_from, date_to)
    by_day = [
        DaySpending(
            date=d,
            spent=float(spent_by_day.get(d, ZERO)),
            paid_out=float(paid_by_day.get(d, ZERO)),
        )
        for d in sorted(set(spent_by_day) | set(paid_by_day))
    ]

    today = business_today()
    due = await repository.due_between(session, today, today + timedelta(days=14), limit=8)
    due_categories = await repository.category_names(session, {e.category_id for e in due})

    buckets: dict[str, tuple[Decimal, int]] = {key: (ZERO, 0) for key, _, _ in AGING}
    buckets["over_90"] = (ZERO, 0)
    overdue = ZERO
    owed = ZERO
    bills = await repository.open_bills(session)
    for expense_date, due_date, balance in bills:
        days_late = (today - _due(expense_date, due_date)).days
        key = _aging_key(days_late)
        amount, count = buckets[key]
        buckets[key] = (amount + balance, count + 1)
        owed += balance
        if days_late > 0:
            overdue += balance

    sales_in = await sales_service.totals_by_account(session, date_from, date_to)
    paid_out = await repository.paid_by_account(session, date_from, date_to)
    moved_in, moved_out = await repository.transfers_between(session, date_from, date_to)
    added, withdrawn = await repository.adjustments_between(session, date_from, date_to)
    accounts = await list_accounts(session)
    return FinanceSummary(
        date_from=date_from,
        date_to=date_to,
        spent=float(spent),
        records=sum(n for _, _, n in categories),
        paid_out=float(sum(paid_out.values(), ZERO)),
        by_category=[
            CategoryTotal(category_id=c, name=category_names.get(c, "—"), amount=float(a), count=n)
            for c, a, n in categories
        ],
        by_truck=by_truck,
        by_month=by_month,
        by_day=by_day,
        top_payees=[
            PayeeTotal(payee=p, amount=float(a), count=n)
            for p, a, n in await repository.expenses_by_payee(session, date_from, date_to, limit=5)
        ],
        due_soon=[
            DuePayable(
                id=e.id,
                payee=e.payee,
                category_name=due_categories.get(e.category_id, "—"),
                due_date=e.due_date or e.expense_date,
                balance=float(e.amount - e.amount_paid),
            )
            for e in due
        ],
        payables=Payables(
            owed=float(owed),
            overdue=float(overdue),
            count=len(bills),
            aging=[
                AgingBucket(key=key, amount=float(a), count=n) for key, (a, n) in buckets.items()
            ],
        ),
        accounts=[
            AccountActivity(
                id=a.id,
                name=a.name,
                category=a.category,
                balance=a.balance,
                money_in=float(
                    sales_in.get(a.id, ZERO) + moved_in.get(a.id, ZERO) + added.get(a.id, ZERO)
                ),
                money_out=float(
                    paid_out.get(a.id, ZERO) + moved_out.get(a.id, ZERO) + withdrawn.get(a.id, ZERO)
                ),
            )
            for a in accounts.items
        ],
        cash_total=accounts.total_balance,
    )


# --- receipts ------------------------------------------------------------------------------------

RECEIPTS = "receipts"
RECEIPT_MAX_BYTES = 3 * 1024 * 1024
# Allowed files, recognised by their first bytes (not by the name or the browser's word for it).
_SIGNATURES: tuple[tuple[str, str, bytes], ...] = (
    ("application/pdf", ".pdf", b"%PDF-"),
    ("image/jpeg", ".jpg", b"\xff\xd8\xff"),
    ("image/png", ".png", b"\x89PNG\r\n\x1a\n"),
)


def _receipt_kind(data: bytes) -> tuple[str, str] | None:
    for content_type, extension, start in _SIGNATURES:
        if data.startswith(start):
            return content_type, extension
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


def _clean_name(name: str | None, extension: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '"<>|:*?')[:200]
    return base or f"receipt{extension}"


async def set_receipt(
    session: AsyncSession,
    user: CurrentUser,
    expense_id: uuid.UUID,
    data: bytes,
    filename: str | None,
) -> ExpenseDetail:
    """Attach (or replace) the receipt: ≤ 3 MB, PDF / JPEG / PNG / WebP."""
    expense = await _get_expense(session, expense_id, lock=True)
    if expense.cancelled_at is not None:
        raise BusinessRuleError("This record is cancelled", code="expense_cancelled")
    if not data:
        raise _fields({"file": "The file is empty"})
    if len(data) > RECEIPT_MAX_BYTES:
        raise BusinessRuleError(
            "The file is larger than 3 MB",
            code="file_too_large",
            details={"fields": {"file": "At most 3 MB"}},
        )
    kind = _receipt_kind(data)
    if kind is None:
        raise BusinessRuleError(
            "Upload a PDF, JPG, PNG or WebP file",
            code="file_type_not_allowed",
            details={"fields": {"file": "PDF, JPG, PNG or WebP only"}},
        )
    content_type, extension = kind
    old = expense.receipt_key
    expense.receipt_key = storage.save(RECEIPTS, data, extension)
    expense.receipt_name = _clean_name(filename, extension)
    expense.receipt_type = content_type
    expense.receipt_size = len(data)
    expense.edited_by = user.id
    expense.edited_at = utcnow()
    await session.commit()
    storage.delete(RECEIPTS, old)
    return await get_expense(session, expense.id)


@dataclass(frozen=True)
class ReceiptFile:
    path: str
    name: str
    content_type: str


async def get_receipt(session: AsyncSession, expense_id: uuid.UUID) -> ReceiptFile:
    expense = await _get_expense(session, expense_id)
    if not expense.receipt_key:
        raise NotFoundError("This record has no receipt")
    path = storage.path_of(RECEIPTS, expense.receipt_key)
    if not path.exists():
        raise NotFoundError("The receipt file is missing")
    return ReceiptFile(
        str(path),
        expense.receipt_name or "receipt",
        expense.receipt_type or "application/octet-stream",
    )


async def remove_receipt(
    session: AsyncSession, user: CurrentUser, expense_id: uuid.UUID
) -> ExpenseDetail:
    expense = await _get_expense(session, expense_id, lock=True)
    old = expense.receipt_key
    if old is None:
        raise NotFoundError("This record has no receipt")
    expense.receipt_key = expense.receipt_name = expense.receipt_type = None
    expense.receipt_size = None
    expense.edited_by = user.id
    expense.edited_at = utcnow()
    await session.commit()
    storage.delete(RECEIPTS, old)
    return await get_expense(session, expense.id)


# --- test data (`tasks.py seed-finance`) ---------------------------------------------------------

SEED_NOTE = "Test data (seed-finance)"
SEED_CODES = ("TEST-CASH", "TEST-MOMO", "TEST-BANK")


async def expense_references_taken(session: AsyncSession, references: Sequence[str]) -> set[str]:
    """References already recorded on an expense (so an import can skip those rows)."""
    return await repository.references_in(session, references)


async def fill_missing_payees(session: AsyncSession, payees: dict[str, str]) -> int:
    """Set the payee of expenses found by reference, only where none is recorded (for an import
    whose first sheet had lost them). Returns how many were filled."""
    filled = 0
    for expense in await repository.expenses_by_reference(session, list(payees)):
        if expense.payee is None and expense.reference is not None:
            expense.payee = payees[expense.reference]
            filled += 1
    await session.commit()
    return filled


async def set_recorder_by_note(session: AsyncSession, note_prefix: str, user_id: uuid.UUID) -> int:
    """Record every expense whose note starts with `note_prefix` (an import) and its payments as
    entered by `user_id`. Returns how many expenses changed."""
    expenses = await repository.expenses_with_note_prefix(session, note_prefix)
    for e in expenses:
        e.recorded_by = user_id
    for p in await repository.payments_of_expenses(session, [e.id for e in expenses]):
        p.recorded_by = user_id
    await session.commit()
    return len(expenses)


async def remove_by_note(
    session: AsyncSession, note_prefix: str, category_names: Sequence[str] = ()
) -> tuple[int, int, int]:
    """Delete every expense whose note starts with `note_prefix` (an import), its payments and
    receipt, then the named categories if no expense uses them any more. Returns (expenses,
    payments, categories) deleted."""
    expenses = await repository.expenses_with_note_prefix(session, note_prefix)
    payments = await repository.payments_of_expenses(session, [e.id for e in expenses])
    receipts = [e.receipt_key for e in expenses if e.receipt_key]
    await repository.delete_all(session, payments)
    await repository.delete_all(session, expenses)
    categories = []
    for name in category_names:
        category = await repository.category_named(session, name)
        if category is not None and await repository.category_count(session, category.id) == 0:
            categories.append(category)
    await repository.delete_all(session, categories)
    await session.commit()
    for key in receipts:
        storage.delete(RECEIPTS, key)
    return len(expenses), len(payments), len(categories)


async def seed_accounts_exist(session: AsyncSession) -> bool:
    return bool(await repository.accounts_with_codes(session, SEED_CODES))


async def remove_seed_data(session: AsyncSession) -> tuple[int, int]:
    """Delete the test accounts and test records made by `seed-finance` (and their payments,
    transfers and funds movements). Refuses when a real record used a test account. Returns
    (accounts, records) deleted."""
    accounts = await repository.accounts_with_codes(session, SEED_CODES)
    expenses = await repository.expenses_with_note(session, SEED_NOTE)
    account_ids = {a.id for a in accounts}
    expense_ids = {e.id for e in expenses}
    payments = await repository.payments_touching(session, account_ids, expense_ids)
    foreign = [p for p in payments if p.expense_id not in expense_ids]
    if foreign or any([await sales_service.has_sales_in(session, a) for a in account_ids]):
        raise BusinessRuleError(
            "Real records use a test account: move or cancel them first",
            code="test_account_in_use",
        )
    transfers, adjustments = await repository.movements_of(session, account_ids)
    await repository.delete_all(session, [*payments, *transfers, *adjustments])
    await repository.delete_all(session, expenses)
    await repository.delete_all(session, accounts)
    await session.commit()
    return len(accounts), len(expenses)
