"""Sample data for trying Kulmax out: `python tasks.py seed-sample`.

Creates, through the same service functions the API uses (so every business rule applies):
- 3 staff accounts (one per role) and 6 verified clients, all with one password
- 5 trucks (4 cold-chain, 1 other)
- 15 orders across every status, with messages, payments (sales) and one one-off sale
- ~3 hours of temperature + GPS readings for the trucks on the road; one truck's cooling fails
  at the end (a "too warm" and a "cooling off" incident)
- 2 website inquiries

Everything is marked so it is easy to recognise: emails end in `@sample.kulmax.rw`, names and
companies start with "Sample", plates are `RAS 9xx S`, gateway devices `SAMPLE-0x`. The data stays
(there is no remove command). Run it once: a second run stops, because the sample trucks exist.

Readings go through the real ingest path with a temporary live API key ("Sample gateway"),
revoked as soon as the seed is done. After the seed the sample trucks stop reporting, so within
minutes the worker opens a "No data" incident for each cold-chain truck still on the road, just
like a real gateway that goes quiet.

    python tasks.py seed-sample [--password P]                    # development
    python tasks.py seed-sample --confirm-production [--password P]  # live server
"""

import argparse
import asyncio
import getpass
import math
import random
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentClient, CurrentUser
from app.core.config import get_settings
from app.core.db import get_engine, get_session_factory
from app.core.pagination import PageParams
from app.core.roles import Role
from app.core.time import business_today
from app.features import import_feature_modules
from app.features.api_keys import service as api_keys_service
from app.features.api_keys.models import ApiKeyMode
from app.features.api_keys.schemas import ApiKeyCreate
from app.features.clients import service as clients_service
from app.features.clients.models import BusinessCategory, ClientType, TransportNeeded
from app.features.clients.schemas import SignupIn
from app.features.inquiries import service as inquiries_service
from app.features.inquiries.schemas import InquiryIn
from app.features.order_messages import service as messages_service
from app.features.orders import service as orders_service
from app.features.orders.models import OrderStatus, ServiceType
from app.features.orders.schemas import (
    LineIn,
    OrderClientCreate,
    OrderOpsCreate,
    OrderStatusChange,
)
from app.features.readings import service as readings_service
from app.features.readings.adapters import KulmaxV1Payload
from app.features.sales import service as sales_service
from app.features.sales.models import PaymentMethod
from app.features.sales.schemas import SaleCreate
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service
from app.features.vehicles.models import VehicleType
from app.features.vehicles.schemas import VehicleCreate

DOMAIN = "sample.kulmax.rw"
MARKER_PLATE = "RAS901S"  # the first sample truck: if it exists, the sample data is already there

STAFF = (
    (f"admin@{DOMAIN}", "Sample Admin", Role.ADMIN),
    (f"dispatcher@{DOMAIN}", "Sample Dispatcher", Role.STAFF),
    (f"accountant@{DOMAIN}", "Sample Accountant", Role.ACCOUNTANT),
)

# (plate, type, gateway device id or None)
TRUCKS = (
    ("RAS 901 S", VehicleType.COLD_CHAIN, "SAMPLE-01"),
    ("RAS 902 S", VehicleType.COLD_CHAIN, "SAMPLE-02"),
    ("RAS 903 S", VehicleType.COLD_CHAIN, "SAMPLE-03"),
    ("RAS 904 S", VehicleType.COLD_CHAIN, "SAMPLE-04"),
    ("RAS 905 S", VehicleType.OTHER, None),
)

# Kigali depot → destination, used for the GPS track of each truck on the road.
KIGALI = (-1.9441, 30.0619)
ROUTES = {
    "Musanze": [KIGALI, (-1.7870, 29.9900), (-1.6400, 29.8000), (-1.4996, 29.6344)],
    "Huye": [KIGALI, (-2.0700, 29.9500), (-2.3000, 29.8000), (-2.5967, 29.7394)],
    "Rwamagana": [KIGALI, (-1.9600, 30.2000), (-1.9487, 30.4347)],
}

PAYMENT_METHODS = (
    PaymentMethod.MOBILE_MONEY,
    PaymentMethod.BANK_TRANSFER,
    PaymentMethod.CASH,
)


def _clients(password: str) -> list[SignupIn]:
    individual = dict(type=ClientType.INDIVIDUAL, password=password)
    business = dict(type=ClientType.BUSINESS, password=password)
    return [
        SignupIn(
            **business,
            full_name="Sample Alice Uwase",
            company_name="Sample Fresh Foods Ltd",
            phone="+250788900101",
            email=f"freshfoods@{DOMAIN}",
            address="Kigali, Kicukiro, KK 15 Rd",
            business_category=BusinessCategory.FOOD_BEVERAGE,
            tin_number="900000101",
            transport_needed=TransportNeeded.REFRIGERATED,
        ),
        SignupIn(
            **business,
            full_name="Sample Jean Mugisha",
            company_name="Sample Hills Hotel",
            phone="+250788900102",
            email=f"hillshotel@{DOMAIN}",
            address="Musanze, NM 4 St",
            business_category=BusinessCategory.HOSPITALITY,
            tin_number="900000102",
            transport_needed=TransportNeeded.FOOD_DELIVERY,
        ),
        SignupIn(
            **business,
            full_name="Sample Grace Mukamana",
            company_name="Sample Agro Cooperative",
            phone="+250788900103",
            email=f"agrocoop@{DOMAIN}",
            address="Rwamagana, Eastern Province",
            business_category=BusinessCategory.AGRICULTURE,
            tin_number="900000103",
            transport_needed=TransportNeeded.FRESH_PRODUCE,
        ),
        SignupIn(
            **business,
            full_name="Sample Eric Habimana",
            company_name="Sample City Market",
            phone="+250788900104",
            email=f"citymarket@{DOMAIN}",
            address="Huye, Southern Province",
            business_category=BusinessCategory.RETAIL,
            tin_number="900000104",
            transport_needed=TransportNeeded.PARCEL_DELIVERY,
        ),
        SignupIn(
            **individual,
            full_name="Sample Diane Ingabire",
            phone="+250788900105",
            email=f"diane@{DOMAIN}",
            address="Kigali, Gasabo",
            transport_needed=TransportNeeded.PARCEL_DELIVERY,
        ),
        SignupIn(
            **individual,
            full_name="Sample Patrick Niyonzima",
            phone="+250788900106",
            email=f"patrick@{DOMAIN}",
            address="Kigali, Nyarugenge",
            transport_needed=TransportNeeded.OTHER,
        ),
    ]


@dataclass
class OrderPlan:
    client: int | None  # index into the clients list; None = phone order without an account
    via_portal: bool  # created by the client on the portal (else by staff)
    status: OrderStatus
    cold: bool
    pickup: str
    destination: str
    goods: list[tuple[str, str]]
    price: int
    truck: int | None = None  # index into TRUCKS, for dispatched / delivered
    paid: float = 0.0  # share of the price already paid
    route: str | None = None  # dispatched trucks: GPS track and readings
    breach: bool = False  # readings go above the limit at the end → incident


PLANS = [
    # pending: new requests waiting for the dispatcher
    OrderPlan(
        0,
        True,
        OrderStatus.PENDING,
        True,
        "Kigali, Kicukiro depot",
        "Rubavu, Gisenyi",
        [("Frozen fish", "40 boxes")],
        450_000,
    ),
    OrderPlan(
        4,
        True,
        OrderStatus.PENDING,
        False,
        "Kigali, Gasabo",
        "Kigali, Kicukiro",
        [("Furniture: sofa and table", "2 items")],
        60_000,
    ),
    OrderPlan(
        None,
        False,
        OrderStatus.PENDING,
        True,
        "Kigali, Nyabugogo",
        "Nyagatare",
        [("Fresh milk", "800 litres")],
        380_000,
    ),
    # confirmed: driver and price agreed, not on the road yet
    OrderPlan(
        1,
        True,
        OrderStatus.CONFIRMED,
        True,
        "Kigali, Kimironko market",
        "Musanze",
        [("Vegetables", "60 crates"), ("Fruit", "25 crates")],
        320_000,
        paid=0.5,
    ),
    OrderPlan(
        3,
        False,
        OrderStatus.CONFIRMED,
        False,
        "Kigali, Nyarugenge",
        "Huye",
        [("Packaged goods", "120 cartons")],
        280_000,
    ),
    OrderPlan(
        5,
        True,
        OrderStatus.CONFIRMED,
        False,
        "Kigali, Remera",
        "Muhanga",
        [("Household boxes", "15 boxes")],
        90_000,
    ),
    # dispatched: on the road now, with readings (one goes too warm → incident)
    OrderPlan(
        1,
        False,
        OrderStatus.DISPATCHED,
        True,
        "Kigali depot",
        "Musanze, Hills Hotel",
        [("Frozen chicken", "50 boxes")],
        410_000,
        truck=0,
        route="Musanze",
        breach=True,
    ),
    OrderPlan(
        3,
        True,
        OrderStatus.DISPATCHED,
        True,
        "Kigali depot",
        "Huye, City Market",
        [("Dairy products", "70 crates")],
        360_000,
        truck=1,
        route="Huye",
    ),
    OrderPlan(
        2,
        False,
        OrderStatus.DISPATCHED,
        True,
        "Kigali depot",
        "Rwamagana cooperative",
        [("Vaccines (veterinary)", "12 cool boxes")],
        300_000,
        truck=2,
        route="Rwamagana",
        paid=1.0,
    ),
    # delivered: done, mostly paid
    OrderPlan(
        0,
        True,
        OrderStatus.DELIVERED,
        True,
        "Kigali, Kicukiro depot",
        "Kigali, Kacyiru",
        [("Ice cream", "30 boxes")],
        150_000,
        truck=3,
        paid=1.0,
    ),
    OrderPlan(
        2,
        False,
        OrderStatus.DELIVERED,
        True,
        "Rwamagana",
        "Kigali, Nyabugogo market",
        [("Tomatoes", "90 crates")],
        240_000,
        truck=0,
        paid=1.0,
    ),
    OrderPlan(
        4,
        True,
        OrderStatus.DELIVERED,
        False,
        "Kigali, Gasabo",
        "Kigali, Kanombe",
        [("Electronics", "6 boxes")],
        45_000,
        truck=4,
        paid=0.6,
    ),
    OrderPlan(
        1,
        True,
        OrderStatus.DELIVERED,
        True,
        "Kigali depot",
        "Musanze, Hills Hotel",
        [("Frozen meat", "35 boxes"), ("Butter", "10 boxes")],
        390_000,
        truck=1,
    ),
    # rejected / cancelled
    OrderPlan(
        5,
        True,
        OrderStatus.REJECTED,
        False,
        "Kigali",
        "Bujumbura (Burundi)",
        [("Household goods", "1 truck")],
        0,
    ),
    OrderPlan(
        0,
        True,
        OrderStatus.CANCELLED,
        True,
        "Kigali depot",
        "Rusizi",
        [("Frozen fish", "20 boxes")],
        0,
    ),
]

LIMITS = (2.0, 8.0)  # cold-chain orders: 2 to 8 °C


def _ops_user(user: Any) -> CurrentUser:
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


def _as_client(client: Any) -> CurrentClient:
    return CurrentClient(
        id=client.id, email=client.email, full_name=client.full_name, email_verified=True
    )


def _point(route: list[tuple[float, float]], progress: float) -> tuple[float, float]:
    legs = len(route) - 1
    at = min(progress * legs, legs - 1e-9)
    i = int(at)
    t = at - i
    (a_lat, a_lng), (b_lat, b_lng) = route[i], route[i + 1]
    return a_lat + (b_lat - a_lat) * t, a_lng + (b_lng - a_lng) * t


def _readings(route: str, breach: bool, rng: random.Random) -> list[dict[str, Any]]:
    """Three hours, one reading every 5 minutes, ending now; the truck is ~70% along its route."""
    now = datetime.now(UTC)
    steps = 36
    temp = 4.5
    out: list[dict[str, Any]] = []
    for tick in range(steps):
        at = now - timedelta(minutes=5 * (steps - 1 - tick))
        if breach and tick >= steps - 4:
            temp = min(temp + 1.6, 12.5)  # cooling failure at the end → above 8 °C
        else:
            temp += (4.5 - temp) * 0.35 + rng.uniform(-0.3, 0.3)
        lat, lng = _point(ROUTES[route], 0.7 * tick / (steps - 1))
        speed = round(40 + 20 * abs(math.sin(tick / 3)) + rng.uniform(-5, 5), 1)
        out.append(
            {
                "measured_at": at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "temp_c": round(temp, 1),
                "humidity_pct": rng.randint(64, 78),
                "door_open": False,
                "cooling_on": not (breach and tick >= steps - 4),
                "location": {"lat": round(lat, 5), "lng": round(lng, 5), "speed_kmh": speed},
                "battery_pct": 90 - tick // 3,
                "power_source": "vehicle",
                "signal_dbm": rng.randint(-88, -70),
            }
        )
    return out


async def _seed(password: str) -> int:
    try:
        async with get_session_factory()() as session:
            if await _already_seeded(session):
                print("Sample data is already there (truck RAS 901 S exists). Nothing changed.")
                return 0
            await seed(session, password)
    finally:
        await get_engine().dispose()
    print(
        f"\nSample data ready. Sign in with any @{DOMAIN} account above and the password you gave."
    )
    return 0


async def seed(session: AsyncSession, password: str) -> None:
    """Create all the sample data with `session` (each service call commits its own step)."""
    rng = random.Random(42)  # noqa: S311 - sample values, not security
    today = business_today()

    # --- people ---------------------------------------------------------------------
    staff = {}
    for email, name, role in STAFF:
        user = await users_service.seed_demo_user(
            session, email=email, full_name=name, role=role, password=password
        )
        staff[role] = _ops_user(user)
        print(f"Staff    {role.value:<11} {email}")
    dispatcher, accountant = staff[Role.STAFF], staff[Role.ACCOUNTANT]

    clients = []
    for data in _clients(password):
        clients.append(await clients_service.seed_demo_client(session, data))
        print(f"Client   {data.type.value:<11} {data.email}")

    # --- trucks (each cold-chain truck has a gateway device) -------------------------
    trucks, devices = [], {}
    for plate, kind, device in TRUCKS:
        truck = await vehicles_service.create_vehicle(
            session, VehicleCreate(plate=plate, type=kind)
        )
        trucks.append(truck)
        if device:
            devices[truck.id] = device
        print(f"Truck    {plate:<11} {kind.value}{' + device ' + device if device else ''}")

    # --- orders ---------------------------------------------------------------------
    categories = [c.id for c in await sales_service.list_categories(session)]
    on_road = []
    for n, plan in enumerate(PLANS, start=1):
        order = await _create_order(session, plan, clients, dispatcher, today, n)
        order = await _advance(session, plan, order, dispatcher, trucks, today, n)
        if plan.price and plan.paid:
            amount = round(plan.price * plan.paid)
            await sales_service.record_sale(
                session,
                accountant,
                SaleCreate(
                    sale_date=today - timedelta(days=n % 5),
                    origin=plan.pickup,
                    destination=plan.destination,
                    order_id=order.id,
                    amount=amount,
                    payment_method=PAYMENT_METHODS[n % len(PAYMENT_METHODS)],
                    payment_reference=f"SAMPLE-{n:03d}",
                    note="Sample payment",
                    category_id=categories[n % len(categories)],
                    estimated_distance_km=float(40 + 15 * n),
                ),
            )
        await _messages(session, plan, order, clients, dispatcher)
        if plan.route and plan.truck is not None:
            on_road.append((trucks[plan.truck], plan))
        print(f"Order    {order.reference:<11} {plan.status.value}")

    await sales_service.record_sale(
        session,
        accountant,
        SaleCreate(
            sale_date=today - timedelta(days=2),
            origin="Kigali depot",
            destination="Kigali, Kicukiro",
            vehicle_id=trucks[4].id,
            amount=35_000,
            payment_method=PaymentMethod.CASH,
            note="Sample one-off sale (walk-in customer)",
            category_id=categories[0],
            client_name="Uwase Grace",
            client_phone="0788000123",
            estimated_distance_km=12.5,
        ),
    )
    print("Sale     one-off walk-in sale")

    # --- readings for the trucks on the road (incident on the breach truck) ---------
    gateway, key = await api_keys_service.create_key(
        session, ApiKeyCreate(name="Sample gateway", mode=ApiKeyMode.LIVE), None
    )
    for truck, plan in on_road:
        device = devices.get(truck.id)
        if plan.route is None or device is None:
            continue
        result = await readings_service.ingest(
            session,
            KulmaxV1Payload(
                device_id=device,
                vehicle_plate=truck.plate,
                firmware="sample-1.0",
                readings=_readings(plan.route, plan.breach, rng),
            ),
            key,
        )
        print(f"Readings {truck.plate:<11} {result.accepted} accepted")
    await api_keys_service.revoke(session, gateway.id)

    # --- website inquiries ------------------------------------------------------------
    for name, company, message in (
        ("Sample Claude Nshuti", "Sample Dairy Ltd", "We need 3 trips a week to Huye."),
        ("Sample Aline Uwimana", None, "Do you deliver to Rubavu on weekends?"),
    ):
        await inquiries_service.submit(
            session,
            InquiryIn(
                name=name,
                email=f"inquiry.{name.split()[-1].lower()}@{DOMAIN}",
                company=company,
                phone="+250788900199",
                message=message,
            ),
            ip="sample-seed",
        )
    print("Inquiry  2 website inquiries")


async def _already_seeded(session: Any) -> bool:
    vehicles, _ = await vehicles_service.list_vehicles(
        session, PageParams(page=1, limit=5), search=MARKER_PLATE
    )
    return any(v.plate == MARKER_PLATE for v in vehicles)


async def _create_order(
    session: Any, plan: OrderPlan, clients: list[Any], staff: CurrentUser, today: Any, n: int
) -> Any:
    lines = [LineIn(description=d, quantity=q) for d, q in plan.goods]
    limits = {"min_temp_c": LIMITS[0], "max_temp_c": LIMITS[1]} if plan.cold else {}
    service_type = ServiceType.COLD_CHAIN if plan.cold else ServiceType.OTHER
    requested = today + timedelta(days=1 + n % 6)
    if plan.via_portal and plan.client is not None:
        return await orders_service.create_client_order(
            session,
            _as_client(clients[plan.client]),
            OrderClientCreate(
                service_type=service_type,
                pickup_location=plan.pickup,
                destination=plan.destination,
                requested_collection_date=requested,
                client_notes="Sample order: please call before arrival.",
                lines=lines,
                **limits,
            ),
        )
    client_fields: dict[str, Any] = (
        {"client_id": clients[plan.client].id}
        if plan.client is not None
        else {"contact_name": "Sample Walk-in Caller", "contact_phone": "+250788900150"}
    )
    return await orders_service.create_ops_order(
        session,
        staff,
        OrderOpsCreate(
            **client_fields,
            service_type=service_type,
            pickup_location=plan.pickup,
            destination=plan.destination,
            requested_collection_date=requested,
            internal_notes="Sample order taken by phone.",
            lines=lines,
            **limits,
        ),
    )


async def _advance(
    session: Any,
    plan: OrderPlan,
    order: Any,
    staff: CurrentUser,
    trucks: list[Any],
    today: Any,
    n: int,
) -> Any:
    """Move the order through the statuses up to the planned one, like a dispatcher would."""

    async def to(status: OrderStatus, **fields: Any) -> Any:
        return await orders_service.change_status(
            session, staff, order.id, OrderStatusChange(status=status, **fields)
        )

    if plan.status == OrderStatus.PENDING:
        return order
    if plan.status == OrderStatus.REJECTED:
        return await to(OrderStatus.REJECTED, reason="Sample: we do not cross the border yet.")
    if plan.status == OrderStatus.CANCELLED:
        return await to(OrderStatus.CANCELLED, reason="Sample: the client changed plans.")

    order = await to(
        OrderStatus.CONFIRMED,
        collection_date=today + timedelta(days=n % 3),
        driver_name=f"Sample Driver {n}",
        driver_phone=f"+2507889002{n:02d}",
        agreed_price_rwf=plan.price,
    )
    if plan.status == OrderStatus.CONFIRMED:
        return order
    if plan.truck is None:
        raise ValueError(f"Sample order {n} needs a truck to be {plan.status.value}")
    order = await to(OrderStatus.DISPATCHED, vehicle_id=trucks[plan.truck].id)
    if plan.status == OrderStatus.DISPATCHED:
        # On the road for a while: the 3 hours of sample readings belong to this trip.
        await orders_service.backdate_dispatch_for_sample(
            session, order.id, datetime.now(UTC) - timedelta(hours=3, minutes=10)
        )
        return order
    return await to(OrderStatus.DELIVERED, received_by_name="Sample Receiver")


async def _messages(
    session: Any, plan: OrderPlan, order: Any, clients: list[Any], staff: CurrentUser
) -> None:
    if plan.client is None or plan.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED):
        return
    if plan.status not in (OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.DISPATCHED):
        return
    client = _as_client(clients[plan.client])
    await messages_service.post_as_client(
        session, client, order.id, "Hello, can you confirm the pickup time?"
    )
    if plan.status != OrderStatus.PENDING:
        await messages_service.post_as_staff(
            session, staff, order.id, "Yes: the driver will call you 30 minutes before arrival."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed-sample", description=__doc__.split("\n")[0])
    parser.add_argument("--password", help="Password for every sample account (else a prompt)")
    parser.add_argument(
        "--confirm-production",
        action="store_true",
        help="Required on the live server (APP_ENV=production): the data stays there",
    )
    args = parser.parse_args(argv)

    if get_settings().app_env == "production" and not args.confirm_production:
        print(
            "This is the live database. Sample data stays in lists, totals and reports.\n"
            "Run again with --confirm-production to go ahead.",
            file=sys.stderr,
        )
        return 1
    password = args.password or getpass.getpass("Password for the sample accounts (8+ chars): ")
    if len(password) < 8:
        print("The password needs 8+ characters.", file=sys.stderr)
        return 1

    import_feature_modules("service")  # registers every feature's event handlers (incidents, ...)
    return asyncio.run(_seed(password))


if __name__ == "__main__":
    sys.exit(main())
