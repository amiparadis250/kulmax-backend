"""Ingest (readings.md, Phase 5 contract): API key, plate → truck, time → order, no sensors."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.features.readings.events import READING_RECORDED
from app.features.readings.models import IngestUnmatched, Reading
from app.features.tracking.models import Position
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.orders.conftest import OPS_ORDERS
from tests.fleet import (
    INGEST,
    dispatched_order,
    make_api_key,
    make_truck,
    minutes_ago,
    payload,
    reading,
    send,
)

# The confirmed gateway sample (owner, 2026-12-02), with times moved into the recent past.
SAMPLE = [
    (15, 4.2, -1.9441, 30.0619, 48, False, 88, -77),
    (10, 6.9, -1.9502, 30.0588, 0, True, 88, -81),
    (5, 5.1, -1.9536, 30.0712, 35, False, 87, -79),
]


def _sample(plate: str = "RAE 451 B") -> dict[str, Any]:
    return payload(
        [
            reading(
                minutes_ago(m), t, lat=la, lng=ln, speed=sp, door=d, battery_pct=b, signal_dbm=sig
            )
            for m, t, la, ln, sp, d, b, sig in SAMPLE
        ],
        plate=plate,
    )


async def test_gateway_sample_is_matched_by_plate_and_stored(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    key = await make_api_key(client, admin)

    r = await send(client, key, _sample())

    assert r.status_code == 200, r.text
    assert r.json() == {
        "accepted": 3,
        "duplicates": 0,
        "rejected": [],
        "positions": 3,
        "unmatched_plate": False,
        "stored": True,
        "vehicle_id": truck,
        "orders": [],
    }
    rows = (await session.execute(select(Reading).order_by(Reading.measured_at))).scalars().all()
    assert [float(x.temperature_c) for x in rows] == [4.2, 6.9, 5.1]
    assert [x.door_open for x in rows] == [False, True, False]
    assert all(str(x.vehicle_id) == truck for x in rows)
    assert all(x.device_id == "THS-00017" and x.order_id is None for x in rows)


@pytest.mark.parametrize("plate", ["RAE451B", "rae 451 b", "RAE-451-B"])
async def test_plate_written_any_way_matches(client: AsyncClient, admin: User, plate: str) -> None:
    truck = await make_truck(client, admin)
    key = await make_api_key(client, admin)
    r = await send(client, key, _sample(plate))
    assert r.json()["vehicle_id"] == truck
    assert r.json()["accepted"] == 3


async def test_readings_match_the_order_on_the_road_at_their_time(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    key = await make_api_key(client, admin)
    order = await dispatched_order(client, staff, truck)

    r = await send(client, key, payload([reading(minutes_ago(-0.5)), reading(minutes_ago(-1))]))
    assert r.json()["orders"] == [order["id"]]

    # Delivered: later readings belong to no order.
    h = auth_headers(staff)
    done = await client.post(
        f"{OPS_ORDERS}/{order['id']}/status", json={"status": "delivered"}, headers=h
    )
    assert done.status_code == 200, done.text
    r = await send(client, key, payload([reading(minutes_ago(-2))]))
    assert r.json()["orders"] == []
    rows = (await session.execute(select(Reading).order_by(Reading.measured_at))).scalars().all()
    assert [str(x.order_id) if x.order_id else None for x in rows] == [
        order["id"],
        order["id"],
        None,
    ]


async def test_reading_before_dispatch_has_no_order(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    key = await make_api_key(client, admin)
    await dispatched_order(client, staff, truck)
    r = await send(client, key, payload([reading(minutes_ago(30))]))
    assert r.json()["accepted"] == 1
    assert r.json()["orders"] == []


async def test_unknown_plate_is_logged_not_stored(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    key = await make_api_key(client, admin)
    r = await send(client, key, _sample("RAX 999 Z"))
    assert r.status_code == 200
    assert r.json()["unmatched_plate"] is True
    assert r.json()["accepted"] == 0
    assert (await session.execute(select(Reading))).first() is None
    logged = (await session.execute(select(IngestUnmatched))).scalar_one()
    assert (logged.plate, logged.device_id, logged.reading_count) == ("RAX 999 Z", "THS-00017", 3)

    listed = await client.get("/api/v1/ops/readings/unmatched", headers=auth_headers(admin))
    assert [x["plate"] for x in listed.json()] == ["RAX 999 Z"]


async def test_retired_truck_does_not_match(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    await client.patch(
        f"/api/v1/ops/vehicles/{truck}", json={"is_active": False}, headers=auth_headers(admin)
    )
    key = await make_api_key(client, admin)
    assert (await send(client, key, _sample())).json()["unmatched_plate"] is True


async def test_test_key_matches_but_stores_nothing(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    order = await dispatched_order(client, staff, truck)
    key = await make_api_key(client, admin, mode="test")
    seen: list[Any] = []

    async def capture(e: Any) -> None:
        seen.append(e)

    events.subscribe(READING_RECORDED)(capture)
    try:
        r = await send(client, key, payload([reading(minutes_ago(-1))]))
        unknown = await send(client, key, _sample("RAX 999 Z"))
    finally:
        events.unsubscribe(READING_RECORDED, capture)
    assert r.json()["stored"] is False
    assert r.json()["accepted"] == 1
    assert r.json()["vehicle_id"] == truck
    assert r.json()["orders"] == [order["id"]]
    assert unknown.json()["unmatched_plate"] is True
    assert (await session.execute(select(Reading))).first() is None
    assert (await session.execute(select(IngestUnmatched))).first() is None
    assert seen == []


async def test_retry_is_ignored(client: AsyncClient, admin: User) -> None:
    await make_truck(client, admin)
    key = await make_api_key(client, admin)
    body = _sample()
    await send(client, key, body)
    again = await send(client, key, body)
    assert again.json()["accepted"] == 0
    assert again.json()["duplicates"] == 3


async def test_reading_recorded_published_oldest_first(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    order = await dispatched_order(client, staff, truck)
    key = await make_api_key(client, admin)
    seen: list[Any] = []

    async def capture(e: Any) -> None:
        seen.append(e)

    events.subscribe(READING_RECORDED)(capture)
    try:
        body = payload([reading(minutes_ago(-1), 4.2), reading(minutes_ago(-3), 5.1)])
        body["readings"].reverse()  # a late batch can arrive in any order
        await send(client, key, body)
    finally:
        events.unsubscribe(READING_RECORDED, capture)
    assert [e.temperature_c for e in seen] == [4.2, 5.1]
    assert all(str(e.vehicle_id) == truck and str(e.order_id) == order["id"] for e in seen)


@pytest.mark.parametrize("key", [None, "wrong-key"])
async def test_bad_key_is_401(client: AsyncClient, admin: User, key: str | None) -> None:
    await make_truck(client, admin)
    headers = {"X-Api-Key": key} if key else {}
    r = await client.post(INGEST, json=_sample(), headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"


async def test_revoked_key_and_user_jwt_are_refused(client: AsyncClient, admin: User) -> None:
    await make_truck(client, admin)
    created = await client.post(
        "/api/v1/ops/api-keys",
        json={"name": "Old gateway", "mode": "live"},
        headers=auth_headers(admin),
    )
    key = created.json()["key"]
    assert (await send(client, key, _sample())).status_code == 200
    await client.post(
        f"/api/v1/ops/api-keys/{created.json()['id']}/revoke", headers=auth_headers(admin)
    )
    assert (await send(client, key, _sample())).status_code == 401
    r = await client.post(INGEST, json=_sample(), headers=auth_headers(admin))
    assert r.status_code == 401


async def test_plate_is_required(client: AsyncClient, admin: User) -> None:
    key = await make_api_key(client, admin)
    body = _sample()
    del body["vehicle_plate"]
    assert (await send(client, key, body)).status_code == 422


async def test_no_gps_fix_keeps_temperature(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    await make_truck(client, admin)
    key = await make_api_key(client, admin)
    body = payload(
        [
            reading(minutes_ago(9), lat=None),
            reading(minutes_ago(8), lat=0.0, lng=0.0),
            {**reading(minutes_ago(7)), "location": {"lat": 200, "lng": 30}},
            {k: v for k, v in reading(minutes_ago(6)).items() if k != "location"},
        ]
    )
    r = await send(client, key, body)
    assert r.json()["accepted"] == 4
    assert r.json()["positions"] == 0
    assert (await session.execute(select(Position))).first() is None


async def test_bad_and_future_readings_are_rejected_one_by_one(
    client: AsyncClient, admin: User
) -> None:
    await make_truck(client, admin)
    key = await make_api_key(client, admin)
    body = payload(
        [
            reading(minutes_ago(3)),
            {**reading(minutes_ago(2)), "temp_c": "hot"},
            reading(minutes_ago(-30)),  # 30 minutes in the future
            {"temp_c": 4},
        ]
    )
    result = (await send(client, key, body)).json()
    assert result["accepted"] == 1
    assert [x["index"] for x in result["rejected"]] == [1, 2, 3]
    assert "future" in result["rejected"][1]["reason"]


async def test_batch_limits(client: AsyncClient, admin: User) -> None:
    await make_truck(client, admin)
    key = await make_api_key(client, admin)
    assert (await send(client, key, payload([]))).status_code == 422
    too_many = payload([reading(minutes_ago(600 - i)) for i in range(501)])
    assert (await send(client, key, too_many)).status_code == 422


async def test_history_by_truck_or_order_and_latest(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    truck = await make_truck(client, admin)
    await make_truck(client, admin, "RAC330D")  # nothing sent yet
    key = await make_api_key(client, admin)
    await send(client, key, _sample())
    order = await dispatched_order(client, staff, truck)
    await send(client, key, payload([reading(minutes_ago(-1), 3.3)]))
    h = auth_headers(staff)

    page = (
        await client.get("/api/v1/ops/readings", params={"vehicle_id": truck}, headers=h)
    ).json()
    assert [r["temperature_c"] for r in page["items"]] == [4.2, 6.9, 5.1, 3.3]
    assert page["items"][1]["door_open"] is True
    trip = (
        await client.get("/api/v1/ops/readings", params={"order_id": order["id"]}, headers=h)
    ).json()
    assert [r["temperature_c"] for r in trip["items"]] == [3.3]
    assert (await client.get("/api/v1/ops/readings", headers=h)).status_code == 422

    latest = {
        x["plate"]: x for x in (await client.get("/api/v1/ops/readings/latest", headers=h)).json()
    }
    assert latest["RAE451B"]["temperature_c"] == 3.3
    assert latest["RAC330D"]["temperature_c"] is None

    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.get("/api/v1/ops/readings/latest", headers=accountant)).status_code == 403
    assert (
        await client.get("/api/v1/ops/readings/unmatched", headers=h)
    ).status_code == 403  # admin only
