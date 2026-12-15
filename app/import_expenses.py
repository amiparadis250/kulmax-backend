"""Import the real expenses sheet (CSV export): `python tasks.py import-expenses FILE [--apply]`.

The sheet has one row per expense paid: Date (31/07/2026 09:12), Category, Merchant, reason,
reference, truck, amount, paid through. Every row becomes an expense (paid now) through the same
service function the API uses, so every finance rule applies:
- "paid through" is matched to a money account by name, ignoring case and spaces
  ("MTN MoMo" -> "MTN MOMO"); `--account CODE` sends every row to one account instead;
- categories are matched to the finance categories ignoring case, tidied
  ("Maintenance and Spare" -> "Maintenance and spares") and created if missing;
- Merchant numbers that Excel turned into 2.50795E+11 have lost their digits: those rows get no
  merchant rather than a wrong one ("333388 | 250782624459" style values are kept);
- a plate in "truck" must be an active truck in Kulmax;
- the note says who imported it and when it was paid ("Imported from the expenses sheet by
  Kulmax Admin · paid 31 Jul 2026 at 09:12"; the name is the --recorder-email account's).

Rows whose reference is already on an expense are skipped, so running it twice is safe.
`--fill-merchants` imports nothing: it only fills the merchant of expenses already imported (found
by reference) that have none, from a sheet whose Merchant column is complete. `--set-recorder`
imports nothing either: it records every imported expense (and its payment) as entered by the
`--recorder-email` account. `--remove` undoes the whole import: it deletes every imported expense
(note "Imported from the expenses sheet"), its payment, and the categories the import created
(Maintenance and spares, Mileage) when nothing else uses them.
Without `--apply` it only reads the sheet and shows what it would do (a dry run).

    python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv \
        --recorder-email ernest@kulmax.com [--apply]
"""

import argparse
import asyncio
import csv
import re
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.db import get_engine, get_session_factory
from app.core.time import business_today
from app.features import import_feature_modules
from app.features.finance import service as finance
from app.features.finance.models import ExpenseKind
from app.features.finance.schemas import ExpenseCategoryCreate, ExpenseCreate
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service

IMPORT_NOTE = "Imported from the expenses sheet"
CATEGORIES = {"maintenance and spare": "Maintenance and spares"}
CREATED_CATEGORIES = ("Maintenance and spares", "Mileage")  # not among the built-in categories
SCIENTIFIC = re.compile(r"\d+(\.\d+)?E\+\d+", re.IGNORECASE)


@dataclass(frozen=True)
class Row:
    line: int
    day: date
    time: str | None
    category: str
    payee: str | None
    reason: str | None
    reference: str | None
    plate: str | None
    amount: Decimal
    account: str


class SheetError(ValueError):
    pass


def _key(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _category(raw: str) -> str:
    text = " ".join(raw.split())
    return CATEGORIES.get(text.lower(), text[:1].upper() + text[1:])


def _payee(raw: str) -> str | None:
    text = " ".join(raw.split())
    if not text or SCIENTIFIC.fullmatch(text):
        return None
    return text


def _when(raw: str, line: int) -> tuple[date, str | None]:
    text = raw.strip()
    for fmt, has_time in (("%d/%m/%Y %H:%M", True), ("%d/%m/%Y", False)):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed.date(), parsed.strftime("%H:%M") if has_time else None
    raise SheetError(f"line {line}: date {raw!r} is not like 31/07/2026 09:12")


def _amount(raw: str, line: int) -> Decimal:
    try:
        value = Decimal(raw.replace(",", "").strip())
    except InvalidOperation:
        raise SheetError(f"line {line}: amount {raw!r} is not a number") from None
    if value <= 0:
        raise SheetError(f"line {line}: amount must be above 0")
    return value


def read_sheet(path: Path) -> list[Row]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = {_key(name): name for name in reader.fieldnames or []}
        need = ["date", "category", "merchant", "reason", "reference", "truck", "amount"]
        missing = [n for n in [*need, "paidthrough"] if n not in fields]
        if missing:
            raise SheetError(f"the sheet has no column(s): {', '.join(missing)}")
        rows: list[Row] = []
        for line, raw in enumerate(reader, start=2):
            cell = {n: (raw.get(fields[n]) or "").strip() for n in [*need, "paidthrough"]}
            if not any(cell.values()):
                continue
            day, time = _when(cell["date"], line)
            if not cell["category"]:
                raise SheetError(f"line {line}: no category")
            if not cell["paidthrough"]:
                raise SheetError(f"line {line}: no 'paid through' account")
            rows.append(
                Row(
                    line=line,
                    day=day,
                    time=time,
                    category=_category(cell["category"]),
                    payee=_payee(cell["merchant"]),
                    reason=cell["reason"] or None,
                    reference=cell["reference"] or None,
                    plate=re.sub(r"\s+", "", cell["truck"]).upper() or None,
                    amount=_amount(cell["amount"], line),
                    account=" ".join(cell["paidthrough"].split()),
                )
            )
    refs = Counter(r.reference for r in rows if r.reference)
    twice = sorted(ref for ref, n in refs.items() if n > 1)
    if twice:
        raise SheetError(f"references used on more than one row: {', '.join(twice[:5])}")
    future = [r.line for r in rows if r.day > business_today()]
    if future:
        raise SheetError(f"dates in the future on line(s) {', '.join(map(str, future[:5]))}")
    return rows


def summary(rows: list[Row]) -> None:
    total = sum((r.amount for r in rows), Decimal(0))
    print(f"{len(rows)} expenses, {min(r.day for r in rows)} to {max(r.day for r in rows)}")
    print(f"Total RWF {total:,.0f}")
    by_category: Counter[str] = Counter()
    for r in rows:
        by_category[r.category] += int(r.amount)
    for name, amount in by_category.most_common():
        count = sum(1 for r in rows if r.category == name)
        print(f"  {name:<28} {count:>4} rows  RWF {amount:>13,}")
    for account, count in Counter(r.account for r in rows).most_common():
        print(f"Paid through {account!r}: {count} rows")
    lost = sum(1 for r in rows if r.payee is None)
    if lost:
        print(
            f"{lost} rows have no usable merchant (empty, or digits lost as 2.5E+11): "
            "saved without one"
        )
    plates = sorted({r.plate for r in rows if r.plate})
    if plates:
        print(f"Trucks: {', '.join(plates)}")


async def _recorder(session: AsyncSession, email: str) -> CurrentUser:
    user = await users_service.find_by_email(session, email)
    if user is None:
        raise SystemExit(f"No staff account with the email {email}.")
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


async def _accounts(
    session: AsyncSession, names: set[str], code: str | None
) -> dict[str, uuid.UUID]:
    accounts = (await finance.list_accounts(session)).items
    if code is not None:
        chosen = next((a for a in accounts if a.code.lower() == code.lower()), None)
        if chosen is None:
            raise SystemExit(f"No active money account with the code {code}.")
        return dict.fromkeys(names, chosen.id)
    by_name = {_key(a.name): a.id for a in accounts}
    missing = sorted(n for n in names if _key(n) not in by_name)
    if missing:
        have = ", ".join(f"{a.name} ({a.code})" for a in accounts) or "none"
        raise SystemExit(
            f"No money account named {', '.join(missing)} (accounts: {have}). "
            "Create it in Finance -> Accounts, or pass --account CODE."
        )
    return {n: by_name[_key(n)] for n in names}


async def _categories(session: AsyncSession, names: set[str]) -> dict[str, uuid.UUID]:
    existing = {c.name.lower(): c.id for c in await finance.list_categories(session)}
    for name in sorted(names):
        if name.lower() not in existing:
            made = await finance.create_category(session, ExpenseCategoryCreate(name=name))
            existing[name.lower()] = made.id
            print(f"Created category {name}")
    return {n: existing[n.lower()] for n in names}


async def _trucks(session: AsyncSession, plates: set[str]) -> dict[str, uuid.UUID]:
    found: dict[str, uuid.UUID] = {}
    for plate in sorted(plates):
        truck = await vehicles_service.active_vehicle_by_plate(session, plate)
        if truck is None:
            raise SystemExit(f"Truck {plate} is not an active truck in Kulmax.")
        found[plate] = truck.id
    return found


def import_note(row: Row, recorder_name: str) -> str:
    """The note on an imported expense: who imported it, and the day and time it was paid."""
    paid = f"{row.day.day} {row.day:%b %Y}" + (f" at {row.time}" if row.time else "")
    return f"{IMPORT_NOTE} by {recorder_name} · paid {paid}"


async def import_rows(
    session: AsyncSession, rows: list[Row], recorder_email: str, account_code: str | None = None
) -> tuple[int, int]:
    """Record every new row as an expense. Returns (imported, skipped as already there)."""
    me = await _recorder(session, recorder_email)
    accounts = await _accounts(session, {r.account for r in rows}, account_code)
    categories = await _categories(session, {r.category for r in rows})
    trucks = await _trucks(session, {r.plate for r in rows if r.plate})
    taken = await finance.expense_references_taken(
        session, [r.reference for r in rows if r.reference]
    )
    imported = 0
    for r in rows:
        if r.reference in taken:
            continue
        await finance.create_expense(
            session,
            me,
            ExpenseCreate(
                kind=ExpenseKind.EXPENSE,
                expense_date=r.day,
                category_id=categories[r.category],
                payee=r.payee,
                description=r.reason,
                reference=r.reference,
                amount=r.amount,
                account_id=accounts[r.account],
                vehicle_id=trucks[r.plate] if r.plate else None,
                note=import_note(r, me.full_name),
            ),
        )
        imported += 1
    return imported, len(rows) - imported


async def fill_merchants(session: AsyncSession, rows: list[Row]) -> int:
    """Fill the missing merchant of already imported expenses. Returns how many were filled."""
    payees = {r.reference: r.payee for r in rows if r.reference and r.payee}
    return await finance.fill_missing_payees(session, payees)


async def set_recorder(session: AsyncSession, recorder_email: str) -> int:
    """Record every imported expense as entered by this staff account. Returns how many."""
    me = await _recorder(session, recorder_email)
    return await finance.set_recorder_by_note(session, IMPORT_NOTE, me.id)


async def remove_import(session: AsyncSession) -> tuple[int, int, int]:
    """Delete everything the import added. Returns (expenses, payments, categories)."""
    return await finance.remove_by_note(session, IMPORT_NOTE, CREATED_CATEGORIES)


async def _apply(
    rows: list[Row],
    recorder_email: str,
    account_code: str | None,
    merchants_only: bool,
    recorder_only: bool = False,
    remove: bool = False,
) -> int:
    async with get_session_factory()() as session:
        if remove:
            expenses, payments, categories = await remove_import(session)
            print(
                f"\nDeleted {expenses} imported expense(s), {payments} payment(s) "
                f"and {categories} category(ies)."
            )
        elif recorder_only:
            changed = await set_recorder(session, recorder_email)
            print(f"\n{changed} imported expense(s) now recorded by {recorder_email}.")
        elif merchants_only:
            filled = await fill_merchants(session, rows)
            print(f"\nFilled the merchant of {filled} expense(s); nothing else was changed.")
        else:
            imported, skipped = await import_rows(session, rows, recorder_email, account_code)
            print(f"\nImported {imported} expense(s); skipped {skipped} already in Kulmax.")
    await get_engine().dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="import-expenses", description=__doc__.split("\n")[0])
    parser.add_argument("file", type=Path, help="The expenses sheet exported as CSV")
    parser.add_argument(
        "--recorder-email", required=True, help="Staff account recorded as entering them"
    )
    parser.add_argument(
        "--account", help="Code of the money account for every row (default: by 'paid through')"
    )
    parser.add_argument(
        "--fill-merchants",
        action="store_true",
        help="Only fill missing merchants of expenses already imported (matched by reference)",
    )
    parser.add_argument(
        "--set-recorder",
        action="store_true",
        help="Only change who recorded the imported expenses to --recorder-email",
    )
    parser.add_argument(
        "--remove", action="store_true", help="Undo the import: delete every imported expense"
    )
    parser.add_argument("--apply", action="store_true", help="Import (default: only show)")
    args = parser.parse_args(argv)
    try:
        rows = sorted(read_sheet(args.file), key=lambda r: (r.day, r.time or ""))
    except SheetError as exc:
        print(f"The sheet cannot be imported: {exc}", file=sys.stderr)
        return 1
    if not rows:
        print("The sheet has no rows.", file=sys.stderr)
        return 1
    summary(rows)
    if args.remove:
        print(
            "\n--remove: deletes every expense noted 'Imported from the expenses sheet', its"
            " payment, and the categories Maintenance and spares / Mileage if unused."
        )
    if args.set_recorder:
        print(
            f"\n--set-recorder: every imported expense will show {args.recorder_email} as recorder."
        )
    if args.fill_merchants:
        usable = sum(1 for r in rows if r.reference and r.payee)
        print(f"\n--fill-merchants: {usable} rows have a merchant to fill in where one is missing.")
    if not args.apply:
        print("\nDry run: nothing was changed. Run again with --apply.")
        return 0
    import_feature_modules("service")
    return asyncio.run(
        _apply(
            rows,
            args.recorder_email,
            args.account,
            args.fill_merchants,
            args.set_recorder,
            args.remove,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
