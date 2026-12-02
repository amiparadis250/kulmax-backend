from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.core.time import utcnow
from app.features.tracking.service import bearing_deg, distance_m
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.fleet import make_sensor, make_truck, minutes_ago, payload, reading, send

LATEST = "/api/v1/ops/tracking/latest"
ROUTE = "/api/v1/ops/tracking/route"


def test_geometry() -> None:
    # Kigali → Huye is roughly 80 km south-west.
    assert 70_000 < distance_m(-1.9441, 30.0619, -2.5967, 29.7394) < 90_000
    assert 200 < bearing_deg(-1.9441, 30.0619, -2.5967, 29.7394) < 220
    assert bearing_deg(0, 0, 1, 0) == 0  # north


async def test_latest_position_heading_and_no_going_back(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    h = auth_headers(staff)

    await send(client, token, payload([reading(minutes_ago(10), lat=-1.9441, lng=30.0619)]))
    first = (await client.get(LATEST, headers=h)).json()[0]
    assert first["heading_deg"] is None

    # ~10 m: too small to change the heading
    await send(client, token, payload([reading(minutes_ago(8), lat=-1.94419, lng=30.0619)]))
    assert (await client.get(LATEST, headers=h)).json()[0]["heading_deg"] is None

    # moving south
    await send(client, token, payload([reading(minutes_ago(5), lat=-1.9541, lng=30.0619)]))
    moved = (await client.get(LATEST, headers=h)).json()[0]
    assert moved["lat"] == -1.9541
    assert 170 < moved["heading_deg"] < 190
    assert moved["stale"] is False

    # a late point from before does not move the truck back
    await send(client, token, payload([reading(minutes_ago(30), lat=-1.5, lng=29.6)]))
    assert (await client.get(LATEST, headers=h)).json()[0]["lat"] == -1.9541


async def test_stale_after_ten_minutes(client: AsyncClient, admin: User, staff: User) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, payload([reading(minutes_ago(25))]))
    assert (await client.get(LATEST, headers=auth_headers(staff))).json()[0]["stale"] is True


async def test_route_history(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    await send(
        client, token, payload([reading(minutes_ago(m), lat=-1.9 - m / 1000) for m in (20, 15, 10)])
    )
    h = auth_headers(staff)
    params = {
        "vehicle_id": truck,
        "from": (utcnow() - timedelta(hours=1)).isoformat(),
        "to": utcnow().isoformat(),
    }
    points = (await client.get(ROUTE, params=params, headers=h)).json()
    assert [p["lat"] for p in points] == [-1.92, -1.915, -1.91]
    too_long = {**params, "from": (utcnow() - timedelta(days=8)).isoformat()}
    assert (await client.get(ROUTE, params=too_long, headers=h)).status_code == 422
    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.get(LATEST, headers=accountant)).status_code == 403


async def test_retired_trucks_leave_the_map(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, payload([reading(minutes_ago(1))]))
    await client.patch(
        f"/api/v1/ops/vehicles/{truck}", json={"is_active": False}, headers=auth_headers(admin)
    )
    assert (await client.get(LATEST, headers=auth_headers(admin))).json() == []
