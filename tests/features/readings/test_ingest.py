from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.features.readings.events import READING_RECORDED
from app.features.readings.models import Reading
from app.features.sensors.models import Sensor
from app.features.tracking.models import Position
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.fleet import INGEST, make_sensor, make_truck, minutes_ago, payload, reading, send

# The confirmed gateway sample (owner, 2026-12-02), with times moved into the recent past.
SAMPLE = [
    (15, 4.2, -1.9441, 30.0619, 48, False, 88, -77),
    (10, 6.9, -1.9502, 30.0588, 0, True, 88, -81),
    (5, 5.1, -1.9536, 30.0712, 35, False, 87, -79),
]


def _sample() -> dict[str, Any]:
    return payload(
        [
            reading(
                minutes_ago(m), t, lat=la, lng=ln, speed=sp, door=d, battery_pct=b, signal_dbm=sig
            )
            for m, t, la, ln, sp, d, b, sig in SAMPLE
        ]
    )


async def test_gateway_sample_is_stored_with_positions(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)

    r = await send(client, token, _sample())

    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 3, "duplicates": 0, "rejected": [], "positions": 3}
    rows = (await session.execute(select(Reading).order_by(Reading.measured_at))).scalars().all()
    assert [float(x.temperature_c) for x in rows] == [4.2, 6.9, 5.1]
    assert [x.door_open for x in rows] == [False, True, False]
    assert all(str(x.vehicle_id) == truck for x in rows)
    sensor = await session.get(Sensor, rows[0].sensor_id, populate_existing=True)
    assert sensor is not None
    assert sensor.firmware == "1.4.2"
    assert sensor.last_seen_at == rows[-1].measured_at
    assert (sensor.battery_pct, sensor.signal_dbm, sensor.power_source) == (87, -79, "vehicle")


async def test_retry_is_ignored(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    body = _sample()
    await send(client, token, body)
    again = await send(client, token, body)
    assert again.json()["accepted"] == 0
    assert again.json()["duplicates"] == 3


async def test_reading_recorded_published_oldest_first(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    seen: list[Any] = []

    async def capture(e: Any) -> None:
        seen.append(e)

    events.subscribe(READING_RECORDED)(capture)
    try:
        body = _sample()
        body["readings"].reverse()  # a late batch can arrive in any order
        await send(client, token, body)
    finally:
        events.unsubscribe(READING_RECORDED, capture)
    assert [e.temperature_c for e in seen] == [4.2, 6.9, 5.1]


@pytest.mark.parametrize("token", [None, "wrong-token"])
async def test_bad_token_is_401(client: AsyncClient, admin: User, token: str | None) -> None:
    truck = await make_truck(client, admin)
    await make_sensor(client, admin, truck)
    headers = {"X-Device-Token": token} if token else {}
    r = await client.post(INGEST, json=_sample(), headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_device_token"


async def test_token_of_another_device_and_user_jwt_are_refused(
    client: AsyncClient, admin: User
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    other = payload([reading(minutes_ago(1))], device_id="THS-99999")
    assert (await send(client, token, other)).status_code == 401
    r = await client.post(INGEST, json=_sample(), headers=auth_headers(admin))
    assert r.status_code == 401


async def test_token_in_body_when_no_header(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    r = await client.post(INGEST, json={**_sample(), "device_token": token})
    assert r.status_code == 200
    assert r.json()["accepted"] == 3


async def test_rotated_and_inactive_sensors_cannot_send(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    sensor_id, token = await make_sensor(client, admin, truck)
    rotated = await client.post(
        f"/api/v1/ops/sensors/{sensor_id}/rotate-token", headers=auth_headers(admin)
    )
    new_token = rotated.json()["device_token"]
    assert (await send(client, token, _sample())).status_code == 401
    assert (await send(client, new_token, _sample())).status_code == 200
    await client.patch(
        f"/api/v1/ops/sensors/{sensor_id}", json={"is_active": False}, headers=auth_headers(admin)
    )
    assert (await send(client, new_token, _sample())).status_code == 401


async def test_no_gps_fix_keeps_temperature(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    body = payload(
        [
            reading(minutes_ago(9), lat=None),
            reading(minutes_ago(8), lat=0.0, lng=0.0),
            {**reading(minutes_ago(7)), "location": {"lat": 200, "lng": 30}},
            {k: v for k, v in reading(minutes_ago(6)).items() if k != "location"},
        ]
    )
    r = await send(client, token, body)
    assert r.json()["accepted"] == 4
    assert r.json()["positions"] == 0
    assert (await session.execute(select(Position))).first() is None


async def test_bad_and_future_readings_are_rejected_one_by_one(
    client: AsyncClient, admin: User
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    body = payload(
        [
            reading(minutes_ago(3)),
            {**reading(minutes_ago(2)), "temp_c": "hot"},
            reading(minutes_ago(-30)),  # 30 minutes in the future
            {"temp_c": 4},
        ]
    )
    r = await send(client, token, body)
    result = r.json()
    assert result["accepted"] == 1
    assert [x["index"] for x in result["rejected"]] == [1, 2, 3]
    assert "future" in result["rejected"][1]["reason"]


async def test_batch_limits(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    assert (await send(client, token, payload([]))).status_code == 422
    too_many = payload([reading(minutes_ago(600 - i)) for i in range(501)])
    assert (await send(client, token, too_many)).status_code == 422


async def test_plate_in_payload_is_ignored_for_routing(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin, "RAD220C")
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, payload([reading(minutes_ago(2))], plate="RAE 451 B"))
    row = (await session.execute(select(Reading))).scalar_one()
    assert str(row.vehicle_id) == truck


async def test_late_batch_does_not_move_last_seen_back(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, payload([reading(minutes_ago(1))]))
    await send(client, token, payload([reading(minutes_ago(30))]))
    sensor = (await session.execute(select(Sensor))).scalar_one()
    await session.refresh(sensor)
    newest = (
        (await session.execute(select(Reading.measured_at).order_by(Reading.measured_at.desc())))
        .scalars()
        .first()
    )
    assert sensor.last_seen_at == newest


async def test_history_and_latest(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    truck = await make_truck(client, admin)
    await make_truck(client, admin, "RAC330D")  # no sensor yet
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, _sample())
    h = auth_headers(staff)

    page = (
        await client.get("/api/v1/ops/readings", params={"vehicle_id": truck}, headers=h)
    ).json()
    assert [r["temperature_c"] for r in page["items"]] == [4.2, 6.9, 5.1]
    assert page["items"][1]["door_open"] is True
    assert (await client.get("/api/v1/ops/readings", headers=h)).status_code == 422

    latest = {
        x["plate"]: x for x in (await client.get("/api/v1/ops/readings/latest", headers=h)).json()
    }
    assert latest["RAE451B"]["temperature_c"] == 5.1
    assert latest["RAE451B"]["lat"] == -1.9536
    assert latest["RAC330D"]["temperature_c"] is None

    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.get("/api/v1/ops/readings/latest", headers=accountant)).status_code == 403
