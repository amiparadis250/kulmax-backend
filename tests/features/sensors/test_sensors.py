from datetime import timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.core.security import hash_opaque_token
from app.core.time import utcnow
from app.features.sensors import service
from app.features.sensors.events import SENSOR_BACK_ONLINE, SENSORS_OFFLINE_DETECTED
from app.features.sensors.models import Sensor, SensorOfflinePeriod
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.fleet import make_sensor, make_truck, minutes_ago, payload, reading, send

URL = "/api/v1/ops/sensors"


async def test_token_shown_once_and_stored_hashed(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    sensor_id, token = await make_sensor(client, admin, truck)
    stored = (await session.execute(select(Sensor))).scalar_one()
    assert stored.token_hash == hash_opaque_token(token)
    assert token not in str(stored.__dict__.values())
    read = (await client.get(f"{URL}/{sensor_id}", headers=auth_headers(admin))).json()
    assert "device_token" not in read
    assert read["online"] is False


async def test_duplicates_and_one_sensor_per_truck(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    await make_sensor(client, admin, truck)
    h = auth_headers(admin)
    dup = await client.post(URL, json={"device_id": "THS-00017"}, headers=h)
    assert dup.json()["error"]["code"] == "device_id_taken"
    second = await client.post(URL, json={"device_id": "THS-2", "vehicle_id": truck}, headers=h)
    assert second.json()["error"]["code"] == "vehicle_has_sensor"
    spare = await client.post(URL, json={"device_id": "THS-3"}, headers=h)
    assert spare.status_code == 201
    assert spare.json()["vehicle_id"] is None


async def test_permissions(client: AsyncClient, admin: User, make_user: MakeUser) -> None:
    truck = await make_truck(client, admin)
    sensor_id, _ = await make_sensor(client, admin, truck)
    staff = auth_headers(await make_user(Role.STAFF))
    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.get(URL, headers=staff)).status_code == 200
    assert (await client.get(URL, headers=accountant)).status_code == 403
    for h in (staff, accountant):
        assert (await client.post(URL, json={"device_id": "X"}, headers=h)).status_code == 403
        assert (
            await client.patch(f"{URL}/{sensor_id}", json={"is_active": False}, headers=h)
        ).status_code == 403
        assert (await client.post(f"{URL}/{sensor_id}/rotate-token", headers=h)).status_code == 403


async def _detect(session: AsyncSession, minutes_from_now: float = 0) -> Any:
    return await service.detect_offline(session, utcnow() + timedelta(minutes=minutes_from_now))


async def test_offline_detection_and_back_online(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    await send(client, token, payload([reading(minutes_ago(5))]))
    offline: list[Any] = []
    online: list[Any] = []

    async def on_offline(e: Any) -> None:
        offline.append(e)

    async def on_online(e: Any) -> None:
        online.append(e)

    events.subscribe(SENSORS_OFFLINE_DETECTED)(on_offline)
    events.subscribe(SENSOR_BACK_ONLINE)(on_online)
    try:
        assert (await _detect(session, 30)).items == []  # 35 min silent < 45
        first = await _detect(session, 45)
        assert len(first.items) == 1
        assert (await _detect(session, 50)).items == []  # still offline: no second period
        assert len(offline) == 1

        await send(client, token, payload([reading(minutes_ago(0))]))
        period = (await session.execute(select(SensorOfflinePeriod))).scalar_one()
        await session.refresh(period)
        assert period.ended_at is not None
        assert period.duration_seconds is not None
        assert period.duration_seconds > 0
        assert len(online) == 1
    finally:
        events.unsubscribe(SENSORS_OFFLINE_DETECTED, on_offline)
        events.unsubscribe(SENSOR_BACK_ONLINE, on_online)


async def test_parked_spare_and_non_cold_trucks_are_never_offline(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    parked = await make_truck(client, admin, "RAA111A")
    other = await make_truck(client, admin, "RAB222B", "other")
    await make_sensor(client, admin, parked, device_id="S1")
    await make_sensor(client, admin, other, device_id="S2")
    await make_sensor(client, admin, None, device_id="S3")
    await client.put(
        f"/api/v1/ops/vehicles/{parked}/in-service",
        json={"in_service": False},
        headers=auth_headers(staff),
    )
    assert (await _detect(session, 120)).items == []


async def test_one_event_lists_every_offline_sensor(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    for i, plate in enumerate(("RAA111A", "RAB222B", "RAC333C")):
        truck = await make_truck(client, admin, plate)
        await make_sensor(client, admin, truck, device_id=f"S{i}")
    event = await _detect(session, 60)  # never reported: baseline = when assigned
    assert len(event.items) == 3


async def test_moving_a_sensor_keeps_old_readings_on_old_truck(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    from app.features.readings.models import Reading

    first = await make_truck(client, admin, "RAA111A")
    second = await make_truck(client, admin, "RAB222B")
    sensor_id, token = await make_sensor(client, admin, first)
    await send(client, token, payload([reading(minutes_ago(10))], plate="RAA 111 A"))
    moved = await client.patch(
        f"{URL}/{sensor_id}", json={"vehicle_id": second}, headers=auth_headers(admin)
    )
    assert moved.json()["vehicle_id"] == second
    await send(client, token, payload([reading(minutes_ago(1))], plate="RAB 222 B"))
    rows = (await session.execute(select(Reading).order_by(Reading.measured_at))).scalars().all()
    assert [str(r.vehicle_id) for r in rows] == [first, second]
