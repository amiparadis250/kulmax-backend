"""Import the real sales sheet (CSV export): `python tasks.py import-sales FILE [--apply]`.

The sheet (one row per paid trip, July to December) has: Date, Order (#001, ...), Origin,
Destination, Distance in Km (Estimation), Plate, Method, Payment Reference, Client Names,
Amount RWF, Category, Recorded by, Note. Every row becomes a sale, through the same service
functions the API uses (so every business rule applies):
- trucks in the sheet are created if missing (refrigerated; change it in Trucks if not), and
  plate typos are fixed (`RA502Z` -> `RAJ502Z`, spaces removed);
- categories are tidied (`Assorted goos` -> `Assorted goods`) and created if missing;
- the person in "Recorded by" gets an accountant account (deactivated until an admin sets a
  password and turns it on) and every sale is recorded under them;
- the newest `--orders` rows (10) also become delivered, paid orders, dated on the trip's day.
  The sheet has no client phone or driver: those orders carry Kulmax's phone number and
  "Not recorded", and say so in their internal notes.

Rows whose payment reference is already in Kulmax are skipped, so running it twice is safe.
Without `--apply` it only reads the sheet and shows what it would do (a dry run).

    python tasks.py import-sales sales.csv --recorder-email ernest@kulmax.com          # look
    python tasks.py import-sales sales.csv --recorder-email ernest@kulmax.com --apply  # import
"""

import argparse
import asyncio
import csv
import secrets
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.config import get_settings
from app.core.db import get_engine, get_session_factory
from app.core.roles import Role
from app.core.time import business_today
from app.features import import_feature_modules
from app.features.orders import service as orders_service
from app.features.orders.models import OrderStatus, ServiceType
from app.features.orders.schemas import LineIn, OrderOpsCreate, OrderStatusChange
from app.features.sales import service as sales_service
from app.features.sales.models import PaymentMethod
from app.features.sales.schemas import SaleCategoryCreate, SaleCreate
from app.features.users import service as users_service
from app.features.users.schemas import UserCreate
from app.features.vehicles import service as vehicles_service
from app.features.vehicles.models import VehicleType
from app.features.vehicles.schemas import VehicleCreate

KULMAX_PHONE = "+250792444435"
PLATE_FIXES = {"RA502Z": "RAJ502Z", "RA503Z": "RAJ503Z"}
CATEGORIES = {
    "fresh produce": "Fresh produce",
    "assorted goos": "Assorted goods",
    "assorted goods": "Assorted goods",
    "medical equipments": "Medical equipment",
    "medical equipment": "Medical equipment",
    "furniture": "Furniture",
    "milk products": "Milk products",
    "drinks": "Drinks",
    "animal feed": "Animal feed",
}
COLD_CATEGORIES = {"Fresh produce", "Milk products", "Medical equipment"}
COLD_LIMITS = (2.0, 8.0)
METHODS = {"momo": PaymentMethod.MOBILE_MONEY, "cash": PaymentMethod.CASH}


@dataclass(frozen=True)
class Row:
    number: str  # the sheet's order number, "#001"
    when: datetime  # Kigali time
    origin: str
    destination: str
    distance_km: float | None
    plate: str
    method: PaymentMethod
    reference: str
    client: str
    amount: int
    category: str
    recorder: str
    note: str

    @property
    def sale_date(self) -> date:
        return self.when.date()


def _plate(raw: str) -> str:
    plate = raw.upper().replace(" ", "")
    return PLATE_FIXES.get(plate, plate)


def _category(raw: str) -> str:
    name = " ".join(raw.split())
    return CATEGORIES.get(name.lower(), name[:1].upper() + name[1:])


def read_sheet(path: Path) -> list[Row]:
    tz = ZoneInfo(get_settings().business_timezone)
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for line, r in enumerate(csv.DictReader(f), start=2):
            if not (r.get("Date") or "").strip():
                continue  # the sheet's empty rows
            try:
                method = METHODS[r["Method"].strip().lower()]
                distance = float(r["Distance in Km (Estimation)"] or 0)
                rows.append(
                    Row(
                        number=r["Order"].strip(),
                        when=datetime.fromisoformat(r["Date"].strip()).replace(tzinfo=tz),
                        origin=r["Origin"].strip(),
                        destination=r["Destination"].strip(),
                        distance_km=distance if distance > 0 else None,
                        plate=_plate(r["Plate"]),
                        method=method,
                        reference=r["Payment Reference"].strip(),
                        client=" ".join(r["Client Names"].split()),
                        amount=int(r["Amount RWF"].replace(",", "").strip()),
                        category=_category(r["Category"]),
                        recorder=r["Recorded by"].strip(),
                        note=(r.get("Note") or "").strip(),
                    )
                )
            except (KeyError, ValueError) as exc:
                raise SystemExit(f"Line {line} of the sheet cannot be read: {exc!r}") from exc
    return rows


def summary(rows: list[Row], orders: int) -> None:
    total = sum(r.amount for r in rows)
    print(f"{len(rows)} sales, {rows[0].sale_date} -> {rows[-1].sale_date}, RWF {total:,}")
    months = Counter(r.when.strftime("%Y-%m") for r in rows)
    print("Per month:  " + ", ".join(f"{m}: {n}" for m, n in sorted(months.items())))
    trucks = Counter(r.plate for r in rows)
    print("Trucks:     " + ", ".join(f"{p} ({n})" for p, n in trucks.items()))
    print(
        "Categories: "
        + ", ".join(f"{c} ({n})" for c, n in Counter(r.category for r in rows).most_common())
    )
    print(f"Clients:    {len({r.client for r in rows})} names")
    print(f"Recorded by: {', '.join(sorted({r.recorder for r in rows}))}")
    print(f"\nThe newest {orders} also become delivered, paid orders:")
    for r in rows[-orders:]:
        print(
            f"  {r.number} {r.sale_date} {r.client:<20} {r.origin} -> {r.destination}"
            f"  {r.plate}  RWF {r.amount:,}"
        )


async def _recorder(session: AsyncSession, email: str, name: str) -> CurrentUser:
    user = await users_service.find_by_email(session, email)
    if user is None:
        user = await users_service.create_user(
            session,
            UserCreate(
                email=email,
                full_name=name,
                role=Role.ACCOUNTANT,
                password=secrets.token_urlsafe(24),  # unknown to anyone: an admin sets one
            ),
        )
        user.is_active = False
        await session.commit()
        print(f"Created {name} <{email}> (accountant, deactivated: set a password in Users)")
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


async def _trucks(session: AsyncSession, plates: set[str]) -> dict[str, uuid.UUID]:
    found = {}
    for plate in sorted(plates):
        truck = await vehicles_service.active_vehicle_by_plate(session, plate)
        if truck is None:
            truck = await vehicles_service.create_vehicle(
                session, VehicleCreate(plate=plate, type=VehicleType.COLD_CHAIN)
            )
            print(f"Created truck {truck.plate}")
        found[plate] = truck.id
    return found


async def _categories(session: AsyncSession, names: set[str]) -> dict[str, uuid.UUID]:
    existing = {
        c.name.lower(): c.id
        for c in await sales_service.list_categories(session, include_inactive=True)
    }
    for name in sorted(names):
        if name.lower() not in existing:
            created = await sales_service.create_category(session, SaleCategoryCreate(name=name))
            existing[name.lower()] = created.id
            print(f"Created category {name}")
    return {name: existing[name.lower()] for name in names}


async def _order_for(
    session: AsyncSession, user: CurrentUser, row: Row, truck_id: uuid.UUID
) -> uuid.UUID:
    cold = row.category in COLD_CATEGORIES
    limits = {"min_temp_c": COLD_LIMITS[0], "max_temp_c": COLD_LIMITS[1]} if cold else {}
    order = await orders_service.create_ops_order(
        session,
        user,
        OrderOpsCreate(
            contact_name=row.client,
            contact_phone=KULMAX_PHONE,
            service_type=ServiceType.COLD_CHAIN if cold else ServiceType.OTHER,
            pickup_location=row.origin,
            destination=row.destination,
            internal_notes=(
                f"Imported from the sales sheet ({row.number}). The sheet has no client phone "
                "or driver: Kulmax's number and 'Not recorded' stand in for them."
            ),
            lines=[LineIn(description=row.category, quantity="1 trip")],
            **limits,
        ),
    )

    async def to(status: OrderStatus, **fields: object) -> None:
        await orders_service.change_status(
            session, user, order.id, OrderStatusChange(status=status, **fields)
        )

    await to(
        OrderStatus.CONFIRMED,
        collection_date=business_today(),
        driver_name="Not recorded",
        driver_phone=KULMAX_PHONE,
        agreed_price_rwf=row.amount,
    )
    await to(OrderStatus.DISPATCHED, vehicle_id=truck_id)
    await to(OrderStatus.DELIVERED)
    await orders_service.backdate_for_import(session, order.id, row.when)
    return order.id


async def import_rows(
    session: AsyncSession, rows: list[Row], recorder_email: str, orders: int
) -> tuple[int, int]:
    """Import the rows not in Kulmax yet. Returns (sales imported, orders made)."""
    known = await sales_service.existing_references(session)
    todo = [r for r in rows if r.reference not in known]
    if len(todo) < len(rows):
        print(f"Skipping {len(rows) - len(todo)} rows already in Kulmax (same reference).")
    if not todo:
        return 0, 0
    user = await _recorder(session, recorder_email, rows[0].recorder)
    trucks = await _trucks(session, {r.plate for r in todo})
    categories = await _categories(session, {r.category for r in todo})
    as_orders = {r.reference for r in rows[-orders:]} if orders else set()

    made_orders = 0
    for row in todo:
        note = f"Imported from the sales sheet, {row.number} (recorded by {row.recorder})"
        if row.note:
            note += f". {row.note}"
        fields: dict[str, object] = {}
        if row.reference in as_orders:
            fields["order_id"] = await _order_for(session, user, row, trucks[row.plate])
            made_orders += 1
        else:
            fields.update(client_name=row.client[:255], vehicle_id=trucks[row.plate])
        await sales_service.record_sale(
            session,
            user,
            SaleCreate(
                sale_date=row.sale_date,
                origin=row.origin,
                destination=row.destination,
                amount=row.amount,
                payment_method=row.method,
                payment_reference=row.reference,
                note=note[:1000],
                category_id=categories[row.category],
                estimated_distance_km=row.distance_km,
                **fields,
            ),
        )
    return len(todo), made_orders


async def _apply(rows: list[Row], recorder_email: str, orders: int) -> int:
    async with get_session_factory()() as session:
        sales, made = await import_rows(session, rows, recorder_email, orders)
    await get_engine().dispose()
    print(f"\nImported {sales} sales, {made} of them with a delivered order.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="import-sales", description=__doc__.split("\n")[0])
    parser.add_argument("file", type=Path, help="The sales sheet exported as CSV")
    parser.add_argument(
        "--recorder-email",
        required=True,
        help="Email for the account of the person in 'Recorded by' (created if missing)",
    )
    parser.add_argument("--orders", type=int, default=10, help="Newest rows that become orders")
    parser.add_argument("--apply", action="store_true", help="Import (default: only show)")
    args = parser.parse_args(argv)

    rows = sorted(read_sheet(args.file), key=lambda r: r.when)
    if not rows:
        print("The sheet has no rows.", file=sys.stderr)
        return 1
    summary(rows, args.orders)
    if not args.apply:
        print("\nDry run: nothing was imported. Run again with --apply to import.")
        return 0
    import_feature_modules("service")  # registers every feature's event handlers
    return asyncio.run(_apply(rows, args.recorder_email, args.orders))


if __name__ == "__main__":
    sys.exit(main())
