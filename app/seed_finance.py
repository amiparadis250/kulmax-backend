"""Test data for Finance: `python tasks.py seed-finance`.

Adds 3 test money accounts (codes TEST-CASH, TEST-MOMO, TEST-BANK) and 5 test records through the
normal finance rules, so every Finance page has something to show while testing:
- 3 expenses, each paid from a test account;
- 2 payables: one not yet due, one overdue and partly paid.
Every record carries the note "Test data (seed-finance)". Running it twice adds nothing (it stops
when the test accounts exist). `--remove` deletes all of it again (only when no real record used a
test account). Without `--apply` it only shows what it would do.

    python tasks.py seed-finance --admin-email admin@kulmax.com                     # look
    python tasks.py seed-finance --admin-email admin@kulmax.com --apply             # add
    python tasks.py seed-finance --admin-email admin@kulmax.com --remove --apply    # remove
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.db import get_engine, get_session_factory
from app.core.errors import AppError
from app.core.roles import Role
from app.core.time import business_today
from app.features import import_feature_modules
from app.features.finance import service as finance
from app.features.finance.models import AccountCategory, ExpenseKind
from app.features.finance.schemas import AccountCreate, ExpenseCreate, PaymentCreate
from app.features.sales.models import PaymentMethod
from app.features.users import service as users_service

ACCOUNTS = (
    ("TEST-CASH", "Test cash", AccountCategory.CASH, PaymentMethod.CASH, 200_000),
    ("TEST-MOMO", "Test MoMo", AccountCategory.MOBILE_MONEY, PaymentMethod.MOBILE_MONEY, 500_000),
    ("TEST-BANK", "Test bank", AccountCategory.BANK, PaymentMethod.BANK_TRANSFER, 2_000_000),
)


@dataclass(frozen=True)
class Record:
    kind: ExpenseKind
    category: str
    payee: str
    reason: str
    amount: int
    days_ago: int
    account: str | None = None  # expense: paid through; payable: part payment from
    due_in: int | None = None  # payable: days from today (negative = overdue)
    paid: int = 0  # payable: part paid


RECORDS = (
    Record(ExpenseKind.EXPENSE, "Fuel", "SP Kicukiro", "Diesel 100 L", 165_000, 3, "TEST-MOMO"),
    Record(
        ExpenseKind.EXPENSE,
        "Tolls and parking",
        "Nyabugogo parking",
        "Parking",
        5_000,
        2,
        "TEST-CASH",
    ),
    Record(
        ExpenseKind.EXPENSE,
        "Repairs and maintenance",
        "Gikondo Truck Garage",
        "Brake pads",
        240_000,
        6,
        "TEST-BANK",
    ),
    Record(
        ExpenseKind.PAYABLE,
        "Rent and utilities",
        "Office landlord",
        "Office rent, this month",
        450_000,
        1,
        due_in=10,
    ),
    Record(
        ExpenseKind.PAYABLE,
        "Government and taxes",
        "RRA",
        "Quarterly tax",
        120_000,
        20,
        "TEST-BANK",
        due_in=-5,
        paid=50_000,
    ),
)


def _due(days: int | None) -> str:
    days = days or 0
    return f"due in {days} days" if days >= 0 else f"overdue by {-days} days"


async def _admin(session: AsyncSession, email: str) -> CurrentUser:
    user = await users_service.find_by_email(session, email)
    if user is None or user.role != Role.ADMIN or not user.is_active:
        raise SystemExit(f"{email} is not an active admin account.")
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


async def add(session: AsyncSession, admin: CurrentUser) -> None:
    accounts = {}
    for code, name, category, account_type, opening in ACCOUNTS:
        account = await finance.create_account(
            session,
            AccountCreate(
                code=code,
                name=name,
                category=category,
                account_type=account_type,
                opening_balance=opening,
                description=finance.SEED_NOTE,
            ),
        )
        accounts[code] = account.id
    categories = {c.name: c.id for c in await finance.list_categories(session)}
    today = business_today()
    for r in RECORDS:
        day = today - timedelta(days=r.days_ago)
        expense = await finance.create_expense(
            session,
            admin,
            ExpenseCreate(
                kind=r.kind,
                expense_date=day,
                due_date=today + timedelta(days=r.due_in) if r.due_in is not None else None,
                category_id=categories[r.category],
                payee=r.payee,
                description=r.reason,
                amount=r.amount,
                note=finance.SEED_NOTE,
                account_id=accounts[r.account]
                if r.kind == ExpenseKind.EXPENSE and r.account
                else None,
            ),
        )
        if r.paid and r.account:
            await finance.add_payment(
                session,
                admin,
                expense.id,
                PaymentCreate(
                    payment_date=day + timedelta(days=1),
                    amount=r.paid,
                    account_id=accounts[r.account],
                ),
            )


async def run(admin_email: str, apply: bool, remove: bool) -> int:
    async with get_session_factory()() as session:
        exists = await finance.seed_accounts_exist(session)
        if remove:
            if not exists:
                print("No test accounts (TEST-CASH, TEST-MOMO, TEST-BANK): nothing to remove.")
                return 0
            print(f"Would delete the 3 test accounts and every record noted '{finance.SEED_NOTE}'.")
            if not apply:
                print("\nDry run: nothing was changed. Run again with --apply to delete them.")
                return 0
            try:
                accounts, records = await finance.remove_seed_data(session)
            except AppError as exc:
                print(exc.message, file=sys.stderr)
                return 1
            print(f"Deleted {accounts} test account(s) and {records} test record(s).")
            await get_engine().dispose()
            return 0

        admin = await _admin(session, admin_email)
        if exists:
            print("The test accounts already exist: nothing to add (use --remove to start again).")
            return 0
        for code, name, _, _, opening in ACCOUNTS:
            print(f"Account  {code:<10} {name:<10} opening RWF {opening:,}")
        for r in RECORDS:
            what = "Expense " if r.kind == ExpenseKind.EXPENSE else "Payable "
            extra = (
                f"paid from {r.account}"
                if r.kind == ExpenseKind.EXPENSE
                else _due(r.due_in) + (f", RWF {r.paid:,} paid" if r.paid else "")
            )
            print(f"{what} {r.payee:<22} RWF {r.amount:>9,}  {r.category} - {extra}")
        if not apply:
            print("\nDry run: nothing was changed. Run again with --apply to add them.")
            return 0
        await add(session, admin)
        print(f"\nAdded 3 test accounts and 5 test records (note: '{finance.SEED_NOTE}').")
    await get_engine().dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed-finance", description=__doc__.split("\n")[0])
    parser.add_argument(
        "--admin-email", required=True, help="Admin recorded as having entered them"
    )
    parser.add_argument("--remove", action="store_true", help="Delete the test data instead")
    parser.add_argument("--apply", action="store_true", help="Do it (default: only show)")
    args = parser.parse_args(argv)
    import_feature_modules("service")
    return asyncio.run(run(args.admin_email, args.apply, args.remove))


if __name__ == "__main__":
    sys.exit(main())
