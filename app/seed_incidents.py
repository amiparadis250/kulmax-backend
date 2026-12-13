"""Example temperature incidents on imported trips: `python tasks.py seed-incidents`.

The sales sheet has no temperature data, so the incident and temperature screens stay empty
until a gateway sends readings. This gives them examples through the real path: for the newest
imported cold-chain orders (from `import-sales`) it
1. gives the trip a realistic length (the import dispatched and delivered it in one instant),
2. sends readings every 5 minutes for it through the normal ingest (a temporary API key,
   revoked after), with one problem per trip: too warm, too cold, door left open,
3. lets the incident rules open the incidents (WhatsApp alerts and bell entries are switched
   off meanwhile: these trips are in the past), and
4. acknowledges and resolves each as the admin during the trip, with a note saying it is an
   example.

Trips that already have incidents are skipped, so running it twice adds nothing. Without
`--apply` it only shows what it would do.

    python tasks.py seed-incidents --admin-email admin@kulmax.com            # look
    python tasks.py seed-incidents --admin-email admin@kulmax.com --apply    # do it
"""

import argparse
import asyncio
import random
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.auth import CurrentUser
from app.core.db import get_engine, get_session_factory
from app.core.pagination import PageParams
from app.core.roles import Role
from app.features import import_feature_modules
from app.features.api_keys import service as api_keys_service
from app.features.api_keys.models import ApiKeyMode
from app.features.api_keys.schemas import ApiKeyCreate
from app.features.incidents import service as incidents_service
from app.features.incidents.events import INCIDENT_RECOVERED, INCIDENTS_OPENED
from app.features.orders import service as orders_service
from app.features.orders.models import OrderStatus, ServiceType
from app.features.readings import service as readings_service
from app.features.readings.adapters import KulmaxV1Payload
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service

IMPORTED = "Imported from the sales sheet"
TRIP = timedelta(hours=4)
STEP = timedelta(minutes=5)
NOTE = "Example incident (seed-incidents): shows how incidents look; not a real event."


@dataclass(frozen=True)
class Problem:
    kind: str  # what goes wrong: high | low | door_open
    label: str
    start: int  # reading number where it starts
    length: int  # readings it lasts


PROBLEMS = (
    Problem("high", "too warm: the cooling struggled for 25 minutes", 18, 5),
    Problem("low", "too cold: below 2 °C for 20 minutes", 26, 4),
    Problem("door_open", "door left open for 15 minutes at a stop", 10, 3),
)


def _readings(dispatched: datetime, problem: Problem, rng: random.Random) -> list[dict[str, Any]]:
    steps = int(TRIP / STEP) - 1  # the last reading comes just before delivery
    out = []
    for tick in range(steps):
        bad = problem.start <= tick < problem.start + problem.length
        temp = 4.8 + rng.uniform(-0.6, 0.6)
        if bad and problem.kind == "high":
            temp = 9.0 + (tick - problem.start) * 0.6 + rng.uniform(0, 0.3)
        elif bad and problem.kind == "low":
            temp = 1.2 - (tick - problem.start) * 0.2 + rng.uniform(-0.2, 0.0)
        at = dispatched + STEP * (tick + 1)
        out.append(
            {
                "measured_at": at.isoformat(timespec="seconds"),
                "temp_c": round(temp, 1),
                "humidity_pct": rng.randint(62, 78),
                "door_open": bad and problem.kind == "door_open",
                "cooling_on": True,
                "battery_pct": 95 - tick // 4,
                "power_source": "vehicle",
            }
        )
    return out


async def _trips(session: AsyncSession, count: int) -> list[Any]:
    """The newest imported, delivered, cold-chain orders without incidents yet."""
    orders, _ = await orders_service.list_ops_orders(
        session,
        PageParams(page=1, limit=100),
        orders_service.OpsListQuery(
            statuses=(OrderStatus.DELIVERED,), service_type=ServiceType.COLD_CHAIN
        ),
    )
    imported = [
        o
        for o in orders
        if (o.internal_notes or "").startswith(IMPORTED) and o.vehicle_id and o.dispatched_at
    ]
    imported.sort(key=lambda o: o.dispatched_at or datetime.min, reverse=True)
    free = [o for o in imported if not await incidents_service.for_order(session, o.id)]
    return free[:count]


async def _admin(session: AsyncSession, email: str) -> CurrentUser:
    user = await users_service.find_by_email(session, email)
    if user is None or user.role != Role.ADMIN or not user.is_active:
        raise SystemExit(f"{email} is not an active admin account.")
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


async def add_examples(
    session: AsyncSession, admin: CurrentUser, trips: list[Any], rng: random.Random
) -> int:
    """Readings with one problem per trip, then the incidents they open, handled. Returns how
    many incidents were added."""
    # Past trips: no WhatsApp alerts or bell entries for them.
    from app.features.notifications import handlers

    events.unsubscribe(INCIDENTS_OPENED, handlers.on_incidents_opened)
    events.unsubscribe(INCIDENT_RECOVERED, handlers.on_incident_recovered)
    key_row, key = await api_keys_service.create_key(
        session, ApiKeyCreate(name="seed-incidents (temporary)", mode=ApiKeyMode.LIVE), None
    )
    made = 0
    try:
        for n, (order, problem) in enumerate(zip(trips, PROBLEMS, strict=False), start=1):
            dispatched = order.dispatched_at
            await orders_service.set_trip_for_import(
                session, order.id, dispatched, dispatched + TRIP
            )
            plates = await vehicles_service.plates_by_ids(session, {order.vehicle_id})
            await readings_service.ingest(
                session,
                KulmaxV1Payload(
                    device_id=f"EXAMPLE-{n:02d}",
                    vehicle_plate=plates[order.vehicle_id],
                    firmware="example",
                    readings=_readings(dispatched, problem, rng),
                ),
                key,
            )
            for incident in await incidents_service.for_order(session, order.id):
                opened = incident.opened_at
                await incidents_service.acknowledge(session, admin, incident.id)
                await incidents_service.resolve(session, admin, incident.id, NOTE)
                await incidents_service.backdate_handling_for_import(
                    session,
                    incident.id,
                    acknowledged_at=opened + timedelta(minutes=6 + 4 * n),
                    resolved_at=opened + timedelta(minutes=35 + 10 * n),
                )
                made += 1
    finally:
        await api_keys_service.revoke(session, key_row.id)
        events.subscribe(INCIDENTS_OPENED)(handlers.on_incidents_opened)
        events.subscribe(INCIDENT_RECOVERED)(handlers.on_incident_recovered)
    return made


async def run(admin_email: str, count: int, apply: bool) -> int:
    rng = random.Random(7)  # noqa: S311 - example values, not security
    async with get_session_factory()() as session:
        admin = await _admin(session, admin_email)
        trips = await _trips(session, count)
        if not trips:
            print("No imported cold-chain trip without incidents: nothing to do.")
            return 0
        for order, problem in zip(trips, PROBLEMS, strict=False):
            day = f"{order.dispatched_at:%Y-%m-%d}"
            print(f"{order.reference} {day} {order.contact_name}: {problem.label}")
        if not apply:
            print("\nDry run: nothing was changed. Run again with --apply to add them.")
            return 0

        made = await add_examples(session, admin, trips, rng)
        print(f"\nAdded {made} example incident(s) on {len(trips)} trip(s), all resolved.")
    await get_engine().dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed-incidents", description=__doc__.split("\n")[0])
    parser.add_argument("--admin-email", required=True, help="Admin who handles the examples")
    parser.add_argument("--count", type=int, default=3, choices=(1, 2, 3), help="Trips (max 3)")
    parser.add_argument("--apply", action="store_true", help="Do it (default: only show)")
    args = parser.parse_args(argv)
    import_feature_modules("service")  # registers the incident rules (they react to readings)
    return asyncio.run(run(args.admin_email, args.count, args.apply))


if __name__ == "__main__":
    sys.exit(main())
