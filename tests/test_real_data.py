"""`tasks.py remove-sample` and `tasks.py import-sales` (app/remove_sample.py,
app/import_sales.py)."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import remove_sample, sample_data
from app.core.roles import Role
from app.features.orders.models import Order, OrderStatus
from app.features.sales.models import Sale, SaleCategory
from app.features.users.models import User
from app.features.vehicles.models import Vehicle
from app.import_sales import import_rows, read_sheet
from tests.conftest import MakeUser

HEADER = (
    ",Date,Order,Origin,Destination,Distance in Km (Estimation),Plate,Method,"
    "Payment Reference,Client Names,Amount RWF,Category,Recorded by,Note\n"
)
ROWS = [
    '1,2026-07-01 12:18:38,#001,Remera,Kimironko,1,RAJ502Z,momo,111,Ben,"15,000",'
    "furniture,Ernest,\n",
    '2,2026-07-02 08:17:51,#002,Kabarore,Masoro,130,RA502Z,momo,222,Souk Farms,"291,300",'
    "Fresh produce,Ernest,\n",
    '3,2026-07-06 00:45:29,#003,Kigali,Bukavu,270,RAJ 503Z,momo,333,Aimable,"400,000",'
    "Assorted goos,Ernest,Paid late\n",
    '4,2026-07-10 14:47:42,#004,Nyagatare,Masoro,180,RAJ503Z,momo,444,Souk Farms,"300,000",'
    "Fresh produce,Ernest,\n",
    ",,,,,,,,,,,,,\n",
]


def _sheet(tmp_path: Path) -> Path:
    path = tmp_path / "sales.csv"
    path.write_text(HEADER + "".join(ROWS), encoding="utf-8")
    return path


async def _count(session: AsyncSession, model: type, *where: object) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


# --- import-sales ------------------------------------------------------------------------------


def test_sheet_is_read_and_tidied(tmp_path: Path) -> None:
    rows = read_sheet(_sheet(tmp_path))

    assert len(rows) == 4  # the empty row is skipped
    assert [r.plate for r in rows] == ["RAJ502Z", "RAJ502Z", "RAJ503Z", "RAJ503Z"]
    assert [r.category for r in rows][:3] == ["Furniture", "Fresh produce", "Assorted goods"]
    assert rows[1].amount == 291_300
    assert rows[0].sale_date == date(2026, 7, 1)


async def test_import_records_every_row_and_makes_the_newest_orders(
    session: AsyncSession, tmp_path: Path
) -> None:
    rows = sorted(read_sheet(_sheet(tmp_path)), key=lambda r: r.when)

    sales, orders = await import_rows(session, rows, "ernest@kulmax.rw", orders=2)

    assert (sales, orders) == (4, 2)
    ernest = (
        await session.execute(select(User).where(User.email == "ernest@kulmax.rw"))
    ).scalar_one()
    assert ernest.role == Role.ACCOUNTANT
    assert ernest.is_active is False  # an admin sets a password and turns it on
    imported = (await session.execute(select(Sale).order_by(Sale.sale_date))).scalars().all()
    assert [s.payment_reference for s in imported] == ["111", "222", "333", "444"]
    assert all(s.recorded_by == ernest.id for s in imported)
    assert imported[0].client_name == "Ben"
    assert imported[2].note is not None
    assert imported[2].note.endswith("(recorded by Ernest). Paid late")
    plates = set((await session.execute(select(Vehicle.plate))).scalars().all())
    assert {"RAJ502Z", "RAJ503Z"} <= plates
    names = set((await session.execute(select(SaleCategory.name))).scalars().all())
    assert {"Furniture", "Assorted goods", "Fresh produce"} <= names

    # The two newest rows are delivered, paid orders dated on the trip's day.
    made = (await session.execute(select(Order).order_by(Order.created_at))).scalars().all()
    assert [o.status for o in made] == [OrderStatus.DELIVERED, OrderStatus.DELIVERED]
    assert [o.contact_name for o in made] == ["Aimable", "Souk Farms"]
    assert [o.collection_date for o in made] == [date(2026, 7, 6), date(2026, 7, 10)]
    assert made[1].agreed_price_rwf == 300_000
    assert {s.order_id for s in imported[2:]} == {o.id for o in made}


async def test_import_twice_adds_nothing(session: AsyncSession, tmp_path: Path) -> None:
    rows = sorted(read_sheet(_sheet(tmp_path)), key=lambda r: r.when)
    await import_rows(session, rows, "ernest@kulmax.rw", orders=1)

    again = await import_rows(session, rows, "ernest@kulmax.rw", orders=1)

    assert again == (0, 0)
    assert await _count(session, Sale) == 4


# --- remove-sample -----------------------------------------------------------------------------


async def test_remove_sample_deletes_only_the_sample_data(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    real_admin = await make_user(Role.ADMIN, email="boss@kulmax.rw")
    rows = sorted(read_sheet(_sheet(tmp_path)), key=lambda r: r.when)
    await import_rows(session, rows, "ernest@kulmax.rw", orders=1)
    await sample_data.seed(session, "sample-pass-1")
    conn = await session.connection()

    found = await remove_sample.find(conn)
    assert len(found["users"]) == 3
    assert len(found["vehicles"]) == 5
    assert len(found["orders"]) == 15
    assert len(found["sales"]) == 6
    assert found["readings"]
    assert found["incidents"]

    await remove_sample.delete(conn, found)

    after = await remove_sample.find(conn)
    assert all(not ids for ids in after.values())
    # The real data is untouched.
    assert await _count(session, Sale) == 4
    assert await _count(session, Order) == 1
    assert await _count(session, User, User.id == real_admin.id) == 1
    left = await conn.scalar(text("SELECT count(*) FROM users WHERE email LIKE '%sample%'"))
    assert left == 0


# --- seed-incidents ----------------------------------------------------------------------------


async def test_example_incidents_come_from_readings_and_are_resolved(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    import random

    from app import seed_incidents
    from app.core.auth import CurrentUser
    from app.features.incidents.models import Incident, IncidentStatus
    from app.features.notifications.models import Channel, Notification
    from app.features.readings.models import Reading

    admin = await make_user(Role.ADMIN)
    rows = sorted(read_sheet(_sheet(tmp_path)), key=lambda r: r.when)
    await import_rows(session, rows, "ernest@kulmax.com", orders=3)
    me = CurrentUser(id=admin.id, email=admin.email, full_name=admin.full_name, role=Role.ADMIN)

    trips = await seed_incidents._trips(session, 3)
    assert len(trips) == 2  # the two fresh-produce (cold-chain) orders; goods are not cold
    rng = random.Random(1)  # noqa: S311 - example values
    made = await seed_incidents.add_examples(session, me, trips, rng)

    incidents = (await session.execute(select(Incident))).scalars().all()
    assert made == len(incidents) == 2
    assert {i.type.value for i in incidents} == {"high", "low"}
    assert all(i.status == IncidentStatus.RESOLVED for i in incidents)
    assert all(i.resolution_note == seed_incidents.NOTE for i in incidents)
    for i in incidents:
        assert i.acknowledged_at is not None
        assert i.resolved_at is not None
        assert i.opened_at < i.acknowledged_at < i.resolved_at
        assert i.order_id in {t.id for t in trips}
    assert await _count(session, Reading) > 80
    # Past trips: no WhatsApp alert was queued.
    assert await _count(session, Notification, Notification.channel == Channel.WHATSAPP) == 0
    # Running it again finds no trip left.
    assert await seed_incidents._trips(session, 3) == []


# --- seed-finance ------------------------------------------------------------------------------


async def test_finance_test_data_is_added_once_and_removed_cleanly(
    session: AsyncSession, make_user: MakeUser
) -> None:
    from app import seed_finance
    from app.core.auth import CurrentUser
    from app.core.errors import BusinessRuleError
    from app.features.finance import service as finance
    from app.features.finance.models import Expense, ExpensePayment, MoneyAccount

    admin = await make_user(Role.ADMIN)
    me = CurrentUser(id=admin.id, email=admin.email, full_name=admin.full_name, role=Role.ADMIN)
    assert not await finance.seed_accounts_exist(session)

    await seed_finance.add(session, me)
    assert await finance.seed_accounts_exist(session)
    accounts = (await session.execute(select(MoneyAccount))).scalars().all()
    assert sorted(a.code for a in accounts) == sorted(finance.SEED_CODES)
    expenses = (await session.execute(select(Expense))).scalars().all()
    assert len(expenses) == 5
    assert all(e.note == finance.SEED_NOTE for e in expenses)
    assert sorted(e.kind.value for e in expenses) == ["expense"] * 3 + ["payable"] * 2
    tax = next(e for e in expenses if e.payee == "RRA")
    assert tax.amount_paid == 50_000

    # A real record paid from a test account blocks removal.
    bank = next(a for a in accounts if a.code == "TEST-BANK")
    session.add(
        Expense(
            kind=tax.kind,
            expense_date=tax.expense_date,
            due_date=tax.due_date,
            category_id=tax.category_id,
            payee="Real supplier",
            amount=1_000,
            amount_paid=0,
            recorded_by=admin.id,
        )
    )
    await session.flush()
    real = (
        await session.execute(select(Expense).where(Expense.payee == "Real supplier"))
    ).scalar_one()
    payment = ExpensePayment(
        expense_id=real.id,
        payment_date=tax.expense_date,
        amount=500,
        account_id=bank.id,
        recorded_by=admin.id,
    )
    session.add(payment)
    await session.flush()
    with pytest.raises(BusinessRuleError) as refused:
        await finance.remove_seed_data(session)
    assert refused.value.code == "test_account_in_use"
    await session.delete(payment)
    await session.flush()
    await session.delete(real)
    await session.flush()

    accounts_gone, records_gone = await finance.remove_seed_data(session)
    assert (accounts_gone, records_gone) == (3, 5)
    assert (await session.execute(select(func.count()).select_from(MoneyAccount))).scalar_one() == 0
    assert (await session.execute(select(func.count()).select_from(Expense))).scalar_one() == 0
    assert (
        await session.execute(select(func.count()).select_from(ExpensePayment))
    ).scalar_one() == 0


# --- import-expenses ---------------------------------------------------------------------------

EXPENSES_CSV = """Date,Category,Merchant,reason,reference,truck,amount,paid through
01/07/2026 09:12,Maintenance and Spare,2.50795E+11,,28897616403,,600,MTN MoMo
01/07/2026 10:24,Fuel,333388 | 250782624459,Diesel,28899144887,,60000,MTN MoMo
02/07/2026 22:14,Mileage,2.50789E+11,,28939292265,,"15,000",MTN MoMo
"""


async def test_import_expenses_records_each_row_once(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    from app.features.finance import service as finance
    from app.features.finance.models import Expense, ExpensePayment
    from app.features.finance.schemas import AccountCreate
    from app.features.sales.models import PaymentMethod
    from app.import_expenses import import_rows as import_expenses
    from app.import_expenses import read_sheet as read_expenses

    ernest = await make_user(Role.ACCOUNTANT, email="ernest@kulmax.com", full_name="Ernest")
    momo = await finance.create_account(
        session,
        AccountCreate(
            name="MTN MOMO",
            code="8848088",
            category="mobile_money",
            account_type=PaymentMethod.MOBILE_MONEY,
            opening_balance=0,
        ),
    )
    sheet = tmp_path / "expenses.csv"
    sheet.write_text(EXPENSES_CSV, encoding="utf-8")
    rows = read_expenses(sheet)
    assert [r.category for r in rows] == ["Maintenance and spares", "Fuel", "Mileage"]

    assert await import_expenses(session, rows, "ernest@kulmax.com") == (3, 0)
    saved = (await session.execute(select(Expense).order_by(Expense.reference))).scalars().all()
    assert [e.payee for e in saved] == [None, "333388 | 250782624459", None]
    assert saved[1].description == "Diesel"
    assert saved[2].amount == 15_000
    assert saved[0].note == "Imported from the expenses sheet by Ernest · paid 1 Jul 2026 at 09:12"
    assert all(e.recorded_by == ernest.id and e.amount_paid == e.amount for e in saved)
    payments = (await session.execute(select(ExpensePayment))).scalars().all()
    assert {p.account_id for p in payments} == {momo.id}
    names = {c.name for c in await finance.list_categories(session)}
    assert {"Maintenance and spares", "Mileage", "Fuel"} <= names

    assert await import_expenses(session, rows, "ernest@kulmax.com") == (0, 3)
    count = select(func.count()).select_from(Expense)
    assert (await session.execute(count)).scalar_one() == 3


async def test_fill_merchants_only_fills_missing_ones(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    from app.features.finance import service as finance
    from app.features.finance.models import Expense
    from app.features.finance.schemas import AccountCreate
    from app.features.sales.models import PaymentMethod
    from app.import_expenses import fill_merchants
    from app.import_expenses import import_rows as import_expenses
    from app.import_expenses import read_sheet as read_expenses

    await make_user(Role.ACCOUNTANT, email="ernest@kulmax.com")
    await finance.create_account(
        session,
        AccountCreate(
            name="MTN MOMO",
            category="mobile_money",
            account_type=PaymentMethod.MOBILE_MONEY,
            opening_balance=0,
        ),
    )
    first = tmp_path / "first.csv"
    first.write_text(EXPENSES_CSV, encoding="utf-8")
    await import_expenses(session, read_expenses(first), "ernest@kulmax.com")

    fixed = tmp_path / "fixed.csv"
    fixed.write_text(
        EXPENSES_CSV.replace("2.50795E+11", "250795123456")
        .replace("2.50789E+11", "250789654321")
        .replace("333388 | 250782624459", "someone else"),
        encoding="utf-8",
    )
    assert await fill_merchants(session, read_expenses(fixed)) == 2
    saved = (await session.execute(select(Expense).order_by(Expense.reference))).scalars().all()
    assert [e.payee for e in saved] == ["250795123456", "333388 | 250782624459", "250789654321"]
    assert await fill_merchants(session, read_expenses(fixed)) == 0


async def test_set_recorder_moves_imported_expenses_and_payments(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    from app.features.finance import service as finance
    from app.features.finance.models import Expense, ExpensePayment
    from app.features.finance.schemas import AccountCreate
    from app.features.sales.models import PaymentMethod
    from app.import_expenses import import_rows as import_expenses
    from app.import_expenses import read_sheet as read_expenses
    from app.import_expenses import set_recorder

    await make_user(Role.ACCOUNTANT, email="ernest@kulmax.com")
    boss = await make_user(Role.ADMIN, email="admin@kulmax.com", full_name="Kulmax Admin")
    await finance.create_account(
        session,
        AccountCreate(
            name="MTN MOMO",
            category="mobile_money",
            account_type=PaymentMethod.MOBILE_MONEY,
            opening_balance=0,
        ),
    )
    sheet = tmp_path / "expenses.csv"
    sheet.write_text(EXPENSES_CSV, encoding="utf-8")
    await import_expenses(session, read_expenses(sheet), "ernest@kulmax.com")

    assert await set_recorder(session, "admin@kulmax.com") == 3
    expenses = (await session.execute(select(Expense))).scalars().all()
    payments = (await session.execute(select(ExpensePayment))).scalars().all()
    assert {e.recorded_by for e in expenses} == {p.recorded_by for p in payments} == {boss.id}


async def test_remove_import_deletes_only_imported_expenses(
    session: AsyncSession, tmp_path: Path, make_user: MakeUser
) -> None:
    from app.core.auth import CurrentUser
    from app.features.finance import service as finance
    from app.features.finance.models import Expense, ExpenseKind, ExpensePayment
    from app.features.finance.schemas import AccountCreate, ExpenseCreate
    from app.features.sales.models import PaymentMethod
    from app.import_expenses import import_rows as import_expenses
    from app.import_expenses import read_sheet as read_expenses
    from app.import_expenses import remove_import

    ernest = await make_user(Role.ACCOUNTANT, email="ernest@kulmax.com")
    momo = await finance.create_account(
        session,
        AccountCreate(
            name="MTN MOMO",
            category="mobile_money",
            account_type=PaymentMethod.MOBILE_MONEY,
            opening_balance=0,
        ),
    )
    sheet = tmp_path / "expenses.csv"
    sheet.write_text(EXPENSES_CSV, encoding="utf-8")
    await import_expenses(session, read_expenses(sheet), "ernest@kulmax.com")
    me = CurrentUser(id=ernest.id, email=ernest.email, full_name="E", role=Role.ACCOUNTANT)
    fuel = next(c for c in await finance.list_categories(session) if c.name == "Fuel")
    await finance.create_expense(
        session,
        me,
        ExpenseCreate(
            kind=ExpenseKind.EXPENSE,
            expense_date=date(2026, 12, 1),
            category_id=fuel.id,
            amount=1_000,
            account_id=momo.id,
        ),
    )

    assert await remove_import(session) == (3, 3, 2)
    left = (await session.execute(select(Expense))).scalars().all()
    assert len(left) == 1
    assert left[0].note is None
    count = select(func.count()).select_from(ExpensePayment)
    assert (await session.execute(count)).scalar_one() == 1
    names = {c.name for c in await finance.list_categories(session, include_inactive=True)}
    assert {"Mileage", "Maintenance and spares"}.isdisjoint(names)
    assert "Fuel" in names
    assert await remove_import(session) == (0, 0, 0)
