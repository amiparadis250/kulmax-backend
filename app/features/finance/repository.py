"""DB queries for `finance`. Only `finance.service` may import this module."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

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

# --- accounts ------------------------------------------------------------------------------------


async def list_accounts(session: AsyncSession, *, include_inactive: bool) -> Sequence[MoneyAccount]:
    query = select(MoneyAccount).order_by(func.lower(MoneyAccount.name))
    if not include_inactive:
        query = query.where(MoneyAccount.is_active.is_(True))
    return (await session.execute(query)).scalars().all()


async def get_account(session: AsyncSession, account_id: uuid.UUID) -> MoneyAccount | None:
    return await session.get(MoneyAccount, account_id)


async def account_with(
    session: AsyncSession,
    *,
    name: str | None = None,
    code: str | None = None,
    other_than: uuid.UUID | None = None,
) -> MoneyAccount | None:
    """The account with this name or code (ignoring case), other than `other_than`."""
    query = select(MoneyAccount)
    if name is not None:
        query = query.where(func.lower(MoneyAccount.name) == name.lower())
    if code is not None:
        query = query.where(func.lower(MoneyAccount.code) == code.lower())
    if other_than is not None:
        query = query.where(MoneyAccount.id != other_than)
    return (await session.execute(query.limit(1))).scalar_one_or_none()


async def account_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(
        select(MoneyAccount.id, MoneyAccount.name).where(MoneyAccount.id.in_(ids))
    )
    return {i: n for i, n in rows.all()}


async def payments_out_by_account(session: AsyncSession) -> dict[uuid.UUID, Decimal]:
    rows = await session.execute(
        select(ExpensePayment.account_id, func.sum(ExpensePayment.amount))
        .where(ExpensePayment.cancelled_at.is_(None))
        .group_by(ExpensePayment.account_id)
    )
    return {a: Decimal(s or 0) for a, s in rows.all()}


async def transfers_by_account(
    session: AsyncSession,
) -> tuple[dict[uuid.UUID, Decimal], dict[uuid.UUID, Decimal]]:
    """(money in, money out) per account from active transfers."""
    active = AccountTransfer.cancelled_at.is_(None)
    rows_in = await session.execute(
        select(AccountTransfer.to_account_id, func.sum(AccountTransfer.amount))
        .where(active)
        .group_by(AccountTransfer.to_account_id)
    )
    rows_out = await session.execute(
        select(AccountTransfer.from_account_id, func.sum(AccountTransfer.amount))
        .where(active)
        .group_by(AccountTransfer.from_account_id)
    )
    return (
        {a: Decimal(s or 0) for a, s in rows_in.all()},
        {a: Decimal(s or 0) for a, s in rows_out.all()},
    )


async def adjustments_by_account(
    session: AsyncSession,
) -> tuple[dict[uuid.UUID, Decimal], dict[uuid.UUID, Decimal]]:
    """(added, withdrawn) per account from active adjustments."""
    rows = await session.execute(
        select(
            AccountAdjustment.account_id,
            AccountAdjustment.direction,
            func.sum(AccountAdjustment.amount),
        )
        .where(AccountAdjustment.cancelled_at.is_(None))
        .group_by(AccountAdjustment.account_id, AccountAdjustment.direction)
    )
    added: dict[uuid.UUID, Decimal] = {}
    withdrawn: dict[uuid.UUID, Decimal] = {}
    for account_id, direction, total in rows.all():
        target = added if direction == FundsDirection.ADD else withdrawn
        target[account_id] = Decimal(total or 0)
    return added, withdrawn


async def account_is_used(session: AsyncSession, account_id: uuid.UUID) -> bool:
    """Whether any payment, transfer or adjustment (cancelled ones too) names this account."""
    queries = [
        select(ExpensePayment.id).where(ExpensePayment.account_id == account_id),
        select(AccountTransfer.id).where(
            or_(
                AccountTransfer.from_account_id == account_id,
                AccountTransfer.to_account_id == account_id,
            )
        ),
        select(AccountAdjustment.id).where(AccountAdjustment.account_id == account_id),
    ]
    for query in queries:
        if (await session.execute(query.limit(1))).first() is not None:
            return True
    return False


async def delete_account(session: AsyncSession, account: MoneyAccount) -> None:
    await session.delete(account)


async def payments_from(
    session: AsyncSession, account_id: uuid.UUID
) -> Sequence[tuple[ExpensePayment, Expense]]:
    rows = await session.execute(
        select(ExpensePayment, Expense)
        .join(Expense, Expense.id == ExpensePayment.expense_id)
        .where(ExpensePayment.account_id == account_id, ExpensePayment.cancelled_at.is_(None))
    )
    return [(p, e) for p, e in rows.all()]


async def transfers_of(session: AsyncSession, account_id: uuid.UUID) -> Sequence[AccountTransfer]:
    rows = await session.execute(
        select(AccountTransfer).where(
            AccountTransfer.cancelled_at.is_(None),
            or_(
                AccountTransfer.from_account_id == account_id,
                AccountTransfer.to_account_id == account_id,
            ),
        )
    )
    return rows.scalars().all()


async def adjustments_of(
    session: AsyncSession, account_id: uuid.UUID
) -> Sequence[AccountAdjustment]:
    rows = await session.execute(
        select(AccountAdjustment).where(
            AccountAdjustment.account_id == account_id, AccountAdjustment.cancelled_at.is_(None)
        )
    )
    return rows.scalars().all()


async def get_adjustment(
    session: AsyncSession, adjustment_id: uuid.UUID, *, lock: bool = False
) -> AccountAdjustment | None:
    query = (
        select(AccountAdjustment)
        .where(AccountAdjustment.id == adjustment_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


# --- categories ----------------------------------------------------------------------------------


async def list_categories(
    session: AsyncSession, *, include_inactive: bool
) -> list[tuple[ExpenseCategory, int]]:
    used = (
        select(Expense.category_id, func.count().label("n"))
        .group_by(Expense.category_id)
        .subquery()
    )
    query = (
        select(ExpenseCategory, func.coalesce(used.c.n, 0))
        .outerjoin(used, used.c.category_id == ExpenseCategory.id)
        .order_by(func.lower(ExpenseCategory.name))
    )
    if not include_inactive:
        query = query.where(ExpenseCategory.is_active.is_(True))
    return [(c, int(n)) for c, n in (await session.execute(query)).all()]


async def get_category(session: AsyncSession, category_id: uuid.UUID) -> ExpenseCategory | None:
    return await session.get(ExpenseCategory, category_id)


async def category_named(
    session: AsyncSession, name: str, other_than: uuid.UUID | None = None
) -> ExpenseCategory | None:
    query = select(ExpenseCategory).where(func.lower(ExpenseCategory.name) == name.lower())
    if other_than is not None:
        query = query.where(ExpenseCategory.id != other_than)
    return (await session.execute(query)).scalar_one_or_none()


async def category_count(session: AsyncSession, category_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(Expense).where(Expense.category_id == category_id)
    return int((await session.execute(query)).scalar_one())


async def category_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(
        select(ExpenseCategory.id, ExpenseCategory.name).where(ExpenseCategory.id.in_(ids))
    )
    return {i: n for i, n in rows.all()}


# --- expenses and payables -----------------------------------------------------------------------


@dataclass(frozen=True)
class ExpenseFilters:
    today: date
    kind: ExpenseKind | None = None
    date_from: date | None = None
    date_to: date | None = None
    due_from: date | None = None
    due_to: date | None = None
    category_id: uuid.UUID | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    statuses: tuple[str, ...] = ("unpaid", "partly_paid", "paid", "overdue")
    q: str | None = None


def _due(today: date) -> ColumnElement[bool]:
    """Not fully paid and past its due date (a bill without one is due on its own date)."""
    return and_(
        Expense.amount_paid < Expense.amount,
        func.coalesce(Expense.due_date, Expense.expense_date) < today,
    )


def _status_condition(status: str, today: date) -> ColumnElement[bool]:
    active = Expense.cancelled_at.is_(None)
    if status == "cancelled":
        return Expense.cancelled_at.is_not(None)
    if status == "paid":
        return and_(active, Expense.amount_paid >= Expense.amount)
    if status == "overdue":
        return and_(active, _due(today))
    not_late = ~_due(today)
    if status == "partly_paid":
        return and_(active, Expense.amount_paid > 0, Expense.amount_paid < Expense.amount, not_late)
    return and_(active, Expense.amount_paid == 0, not_late)


def _expense_conditions(f: ExpenseFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if f.kind is not None:
        where.append(Expense.kind == f.kind)
    if f.date_from is not None:
        where.append(Expense.expense_date >= f.date_from)
    if f.date_to is not None:
        where.append(Expense.expense_date <= f.date_to)
    if f.due_from is not None:
        where.append(Expense.due_date >= f.due_from)
    if f.due_to is not None:
        where.append(Expense.due_date <= f.due_to)
    if f.category_id is not None:
        where.append(Expense.category_id == f.category_id)
    if f.vehicle_id is not None:
        where.append(Expense.vehicle_id == f.vehicle_id)
    if f.order_id is not None:
        where.append(Expense.order_id == f.order_id)
    if f.account_id is not None:
        where.append(
            Expense.id.in_(
                select(ExpensePayment.expense_id).where(ExpensePayment.account_id == f.account_id)
            )
        )
    where.append(or_(*(_status_condition(s, f.today) for s in f.statuses)))
    if f.q:
        like = f"%{f.q.lower()}%"
        where.append(
            or_(
                func.lower(Expense.description).like(like),
                func.lower(Expense.payee).like(like),
                func.lower(Expense.reference).like(like),
            )
        )
    return where


async def list_expenses(
    session: AsyncSession, filters: ExpenseFilters, *, offset: int, limit: int
) -> tuple[Sequence[Expense], int, Decimal, Decimal, Decimal]:
    where = _expense_conditions(filters)
    total, amount, paid = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(Expense.amount), 0),
                func.coalesce(func.sum(Expense.amount_paid), 0),
            )
            .select_from(Expense)
            .where(*where)
        )
    ).one()
    balance = (
        await session.execute(
            select(func.coalesce(func.sum(Expense.amount - Expense.amount_paid), 0)).where(
                *where, Expense.cancelled_at.is_(None)
            )
        )
    ).scalar_one()
    # Payables in due-date order (soonest first); expenses newest first.
    order = (
        (Expense.due_date, Expense.created_at)
        if filters.kind == ExpenseKind.PAYABLE
        else (Expense.expense_date.desc(), Expense.created_at.desc())
    )
    rows = await session.execute(
        select(Expense).where(*where).order_by(*order, Expense.id).offset(offset).limit(limit)
    )
    return (
        rows.scalars().all(),
        int(total or 0),
        Decimal(amount or 0),
        Decimal(paid or 0),
        Decimal(balance or 0),
    )


async def get_expense(
    session: AsyncSession, expense_id: uuid.UUID, *, lock: bool = False
) -> Expense | None:
    query = (
        select(Expense).where(Expense.id == expense_id).execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def payments_of(session: AsyncSession, expense_id: uuid.UUID) -> Sequence[ExpensePayment]:
    rows = await session.execute(
        select(ExpensePayment)
        .where(ExpensePayment.expense_id == expense_id)
        .order_by(ExpensePayment.payment_date, ExpensePayment.created_at)
    )
    return rows.scalars().all()


async def paid_through(
    session: AsyncSession, expense_ids: set[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """The accounts each expense's active payments came from, in payment order."""
    if not expense_ids:
        return {}
    rows = await session.execute(
        select(ExpensePayment.expense_id, ExpensePayment.account_id)
        .where(ExpensePayment.expense_id.in_(expense_ids), ExpensePayment.cancelled_at.is_(None))
        .order_by(ExpensePayment.payment_date, ExpensePayment.created_at)
    )
    found: dict[uuid.UUID, list[uuid.UUID]] = {}
    for expense_id, account_id in rows.all():
        accounts = found.setdefault(expense_id, [])
        if account_id not in accounts:
            accounts.append(account_id)
    return found


async def active_payment_count(session: AsyncSession, expense_id: uuid.UUID) -> int:
    query = (
        select(func.count())
        .select_from(ExpensePayment)
        .where(ExpensePayment.expense_id == expense_id, ExpensePayment.cancelled_at.is_(None))
    )
    return int((await session.execute(query)).scalar_one())


async def first_active_payment_date(session: AsyncSession, expense_id: uuid.UUID) -> date | None:
    query = select(func.min(ExpensePayment.payment_date)).where(
        ExpensePayment.expense_id == expense_id, ExpensePayment.cancelled_at.is_(None)
    )
    value: date | None = (await session.execute(query)).scalar_one()
    return value


async def get_payment(
    session: AsyncSession, payment_id: uuid.UUID, *, lock: bool = False
) -> ExpensePayment | None:
    query = (
        select(ExpensePayment)
        .where(ExpensePayment.id == payment_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


# --- transfers -----------------------------------------------------------------------------------


async def list_transfers(
    session: AsyncSession,
    *,
    date_from: date | None,
    date_to: date | None,
    account_id: uuid.UUID | None,
    offset: int,
    limit: int,
) -> tuple[Sequence[AccountTransfer], int]:
    where: list[ColumnElement[bool]] = []
    if date_from is not None:
        where.append(AccountTransfer.transfer_date >= date_from)
    if date_to is not None:
        where.append(AccountTransfer.transfer_date <= date_to)
    if account_id is not None:
        where.append(
            or_(
                AccountTransfer.from_account_id == account_id,
                AccountTransfer.to_account_id == account_id,
            )
        )
    total = (
        await session.execute(select(func.count()).select_from(AccountTransfer).where(*where))
    ).scalar_one()
    rows = await session.execute(
        select(AccountTransfer)
        .where(*where)
        .order_by(AccountTransfer.transfer_date.desc(), AccountTransfer.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return rows.scalars().all(), int(total)


async def get_transfer(
    session: AsyncSession, transfer_id: uuid.UUID, *, lock: bool = False
) -> AccountTransfer | None:
    query = (
        select(AccountTransfer)
        .where(AccountTransfer.id == transfer_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


# --- summary -------------------------------------------------------------------------------------


def _in_period(date_from: date, date_to: date) -> list[ColumnElement[bool]]:
    return [
        Expense.cancelled_at.is_(None),
        Expense.expense_date >= date_from,
        Expense.expense_date <= date_to,
    ]


def _paid_in(date_from: date, date_to: date) -> list[ColumnElement[bool]]:
    return [
        ExpensePayment.cancelled_at.is_(None),
        ExpensePayment.payment_date >= date_from,
        ExpensePayment.payment_date <= date_to,
    ]


async def expenses_by_category(
    session: AsyncSession, date_from: date, date_to: date
) -> list[tuple[uuid.UUID, Decimal, int]]:
    rows = await session.execute(
        select(Expense.category_id, func.sum(Expense.amount), func.count())
        .where(*_in_period(date_from, date_to))
        .group_by(Expense.category_id)
        .order_by(func.sum(Expense.amount).desc())
    )
    return [(c, Decimal(s or 0), int(n)) for c, s, n in rows.all()]


async def expenses_by_vehicle(
    session: AsyncSession, date_from: date, date_to: date
) -> list[tuple[uuid.UUID | None, Decimal, int]]:
    rows = await session.execute(
        select(Expense.vehicle_id, func.sum(Expense.amount), func.count())
        .where(*_in_period(date_from, date_to))
        .group_by(Expense.vehicle_id)
        .order_by(func.sum(Expense.amount).desc())
    )
    return [(v, Decimal(s or 0), int(n)) for v, s, n in rows.all()]


async def expenses_by_payee(
    session: AsyncSession, date_from: date, date_to: date, limit: int
) -> list[tuple[str, Decimal, int]]:
    """Merchants / payees by amount (names compared ignoring case and spaces at the ends; shown as
    most recently typed)."""
    key = func.lower(func.trim(Expense.payee))
    latest = func.array_agg(
        aggregate_order_by(func.trim(Expense.payee), Expense.created_at.desc())
    )[1]
    rows = await session.execute(
        select(latest, func.sum(Expense.amount), func.count())
        .where(*_in_period(date_from, date_to), Expense.payee.is_not(None))
        .group_by(key)
        .order_by(func.sum(Expense.amount).desc())
        .limit(limit)
    )
    return [(p, Decimal(s or 0), int(n)) for p, s, n in rows.all()]


async def spent_by_month(
    session: AsyncSession, date_from: date, date_to: date
) -> dict[str, Decimal]:
    month = func.to_char(Expense.expense_date, "YYYY-MM")
    rows = await session.execute(
        select(month, func.sum(Expense.amount))
        .where(*_in_period(date_from, date_to))
        .group_by(month)
    )
    return {m: Decimal(s or 0) for m, s in rows.all()}


async def paid_by_month(
    session: AsyncSession, date_from: date, date_to: date
) -> dict[str, Decimal]:
    month = func.to_char(ExpensePayment.payment_date, "YYYY-MM")
    rows = await session.execute(
        select(month, func.sum(ExpensePayment.amount))
        .where(*_paid_in(date_from, date_to))
        .group_by(month)
    )
    return {m: Decimal(s or 0) for m, s in rows.all()}


async def spent_by_day(
    session: AsyncSession, date_from: date, date_to: date
) -> dict[date, Decimal]:
    rows = await session.execute(
        select(Expense.expense_date, func.sum(Expense.amount))
        .where(*_in_period(date_from, date_to))
        .group_by(Expense.expense_date)
    )
    return {d: Decimal(s or 0) for d, s in rows.all()}


async def paid_by_day(session: AsyncSession, date_from: date, date_to: date) -> dict[date, Decimal]:
    rows = await session.execute(
        select(ExpensePayment.payment_date, func.sum(ExpensePayment.amount))
        .where(*_paid_in(date_from, date_to))
        .group_by(ExpensePayment.payment_date)
    )
    return {d: Decimal(s or 0) for d, s in rows.all()}


async def paid_by_account(
    session: AsyncSession, date_from: date, date_to: date
) -> dict[uuid.UUID, Decimal]:
    rows = await session.execute(
        select(ExpensePayment.account_id, func.sum(ExpensePayment.amount))
        .where(*_paid_in(date_from, date_to))
        .group_by(ExpensePayment.account_id)
    )
    return {a: Decimal(s or 0) for a, s in rows.all()}


async def transfers_between(
    session: AsyncSession, date_from: date, date_to: date
) -> tuple[dict[uuid.UUID, Decimal], dict[uuid.UUID, Decimal]]:
    """(in, out) per account from active transfers dated in the period."""
    where = (
        AccountTransfer.cancelled_at.is_(None),
        AccountTransfer.transfer_date >= date_from,
        AccountTransfer.transfer_date <= date_to,
    )
    rows_in = await session.execute(
        select(AccountTransfer.to_account_id, func.sum(AccountTransfer.amount))
        .where(*where)
        .group_by(AccountTransfer.to_account_id)
    )
    rows_out = await session.execute(
        select(AccountTransfer.from_account_id, func.sum(AccountTransfer.amount))
        .where(*where)
        .group_by(AccountTransfer.from_account_id)
    )
    return (
        {a: Decimal(s or 0) for a, s in rows_in.all()},
        {a: Decimal(s or 0) for a, s in rows_out.all()},
    )


async def adjustments_between(
    session: AsyncSession, date_from: date, date_to: date
) -> tuple[dict[uuid.UUID, Decimal], dict[uuid.UUID, Decimal]]:
    """(added, withdrawn) per account from active funds movements dated in the period."""
    rows = await session.execute(
        select(
            AccountAdjustment.account_id,
            AccountAdjustment.direction,
            func.sum(AccountAdjustment.amount),
        )
        .where(
            AccountAdjustment.cancelled_at.is_(None),
            AccountAdjustment.adjustment_date >= date_from,
            AccountAdjustment.adjustment_date <= date_to,
        )
        .group_by(AccountAdjustment.account_id, AccountAdjustment.direction)
    )
    added: dict[uuid.UUID, Decimal] = {}
    withdrawn: dict[uuid.UUID, Decimal] = {}
    for account_id, direction, total in rows.all():
        (added if direction == FundsDirection.ADD else withdrawn)[account_id] = Decimal(total or 0)
    return added, withdrawn


async def due_between(
    session: AsyncSession, first: date, last: date, limit: int
) -> Sequence[Expense]:
    """Open payables due between `first` and `last`, soonest first."""
    rows = await session.execute(
        select(Expense)
        .where(
            Expense.cancelled_at.is_(None),
            Expense.amount_paid < Expense.amount,
            Expense.due_date >= first,
            Expense.due_date <= last,
        )
        .order_by(Expense.due_date, Expense.created_at)
        .limit(limit)
    )
    return rows.scalars().all()


async def open_bills(session: AsyncSession) -> Sequence[tuple[date, date | None, Decimal]]:
    """(date, due date, balance) of every active expense or payable not fully paid."""
    rows = await session.execute(
        select(Expense.expense_date, Expense.due_date, Expense.amount - Expense.amount_paid).where(
            Expense.cancelled_at.is_(None), Expense.amount_paid < Expense.amount
        )
    )
    return [(d, due, Decimal(b)) for d, due, b in rows.all()]


# --- test data (`tasks.py seed-finance`) ---------------------------------------------------------


async def accounts_with_codes(
    session: AsyncSession, codes: Sequence[str]
) -> Sequence[MoneyAccount]:
    rows = await session.execute(select(MoneyAccount).where(MoneyAccount.code.in_(codes)))
    return rows.scalars().all()


async def references_in(session: AsyncSession, references: Sequence[str]) -> set[str]:
    """Which of these references already belong to an expense."""
    if not references:
        return set()
    rows = await session.execute(
        select(Expense.reference).where(Expense.reference.in_(list(references)))
    )
    return {r for r in rows.scalars().all() if r is not None}


async def expenses_by_reference(
    session: AsyncSession, references: Sequence[str]
) -> Sequence[Expense]:
    if not references:
        return []
    rows = await session.execute(select(Expense).where(Expense.reference.in_(list(references))))
    return rows.scalars().all()


async def expenses_with_note_prefix(session: AsyncSession, prefix: str) -> Sequence[Expense]:
    rows = await session.execute(select(Expense).where(Expense.note.startswith(prefix)))
    return rows.scalars().all()


async def payments_of_expenses(
    session: AsyncSession, expense_ids: Sequence[uuid.UUID]
) -> Sequence[ExpensePayment]:
    if not expense_ids:
        return []
    rows = await session.execute(
        select(ExpensePayment).where(ExpensePayment.expense_id.in_(list(expense_ids)))
    )
    return rows.scalars().all()


async def expenses_with_note(session: AsyncSession, note: str) -> Sequence[Expense]:
    return (await session.execute(select(Expense).where(Expense.note == note))).scalars().all()


async def payments_touching(
    session: AsyncSession, account_ids: set[uuid.UUID], expense_ids: set[uuid.UUID]
) -> Sequence[ExpensePayment]:
    rows = await session.execute(
        select(ExpensePayment).where(
            or_(
                ExpensePayment.account_id.in_(account_ids),
                ExpensePayment.expense_id.in_(expense_ids),
            )
        )
    )
    return rows.scalars().all()


async def movements_of(
    session: AsyncSession, account_ids: set[uuid.UUID]
) -> tuple[Sequence[AccountTransfer], Sequence[AccountAdjustment]]:
    transfers = await session.execute(
        select(AccountTransfer).where(
            or_(
                AccountTransfer.from_account_id.in_(account_ids),
                AccountTransfer.to_account_id.in_(account_ids),
            )
        )
    )
    adjustments = await session.execute(
        select(AccountAdjustment).where(AccountAdjustment.account_id.in_(account_ids))
    )
    return transfers.scalars().all(), adjustments.scalars().all()


async def delete_all(session: AsyncSession, rows: Sequence[object]) -> None:
    for row in rows:
        await session.delete(row)
    await session.flush()
