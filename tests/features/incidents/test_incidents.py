from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.features.sensors import service as sensors_service
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.fleet import (
    dispatched_order,
    make_sensor,
    make_truck,
    minutes_ago,
    payload,
    reading,
    send,
)

URL = "/api/v1/ops/incidents"


async def _setup(
    client: AsyncClient, admin: User, staff: User, *, dispatch: bool = True
) -> tuple[str, str, dict[str, Any] | None]:
    truck = await make_truck(client, admin)
    _, token = await make_sensor(client, admin, truck)
    order = await dispatched_order(client, staff, truck) if dispatch else None
    return truck, token, order


async def _incidents(client: AsyncClient, user: User, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (
        await client.get(URL, params=params, headers=auth_headers(user))
    ).json()["items"]
    return items


async def test_two_high_readings_open_one_incident_with_order_and_position(
    client: AsyncClient, admin: User, staff: User
) -> None:
    _, token, order = await _setup(client, admin, staff)
    assert order is not None
    await send(
        client,
        token,
        payload([reading(minutes_ago(20), 5.0), reading(minutes_ago(15), 9.5, lat=-2.1, lng=29.9)]),
    )
    assert await _incidents(client, staff) == []  # one bad reading is a blip

    await send(client, token, payload([reading(minutes_ago(10), 11.2, lat=-2.2, lng=29.85)]))
    incidents = await _incidents(client, staff)
    assert len(incidents) == 1
    i = incidents[0]
    assert (i["type"], i["status"]) == ("high", "open")
    assert i["order_id"] == order["id"]
    assert i["order_reference"] == order["reference"]
    assert i["vehicle_plate"] == "RAE451B"
    assert (i["limit_min_c"], i["limit_max_c"]) == (2, 8)
    assert i["peak_temperature_c"] == 11.2
    assert (i["lat"], i["lng"]) == (-2.2, 29.85)

    # still too warm: same incident, worse peak, no new one
    await send(client, token, payload([reading(minutes_ago(5), 13.0)]))
    again = await _incidents(client, staff)
    assert len(again) == 1
    assert again[0]["peak_temperature_c"] == 13.0

    by_order = await _incidents(client, staff, order_id=order["id"])
    assert len(by_order) == 1


async def test_low_and_equal_to_limit(client: AsyncClient, admin: User, staff: User) -> None:
    _, token, _ = await _setup(client, admin, staff)
    await send(
        client, token, payload([reading(minutes_ago(20), 8.0), reading(minutes_ago(15), 2.0)])
    )
    assert await _incidents(client, staff) == []  # equal to a limit is fine
    await send(
        client, token, payload([reading(minutes_ago(10), 1.0), reading(minutes_ago(5), 0.5)])
    )
    incidents = await _incidents(client, staff)
    assert [x["type"] for x in incidents] == ["low"]
    assert incidents[0]["peak_temperature_c"] == 0.5


async def test_empty_truck_never_alerts(client: AsyncClient, admin: User, staff: User) -> None:
    _, token, _ = await _setup(client, admin, staff, dispatch=False)
    await send(client, token, payload([reading(minutes_ago(m), 15.0) for m in (20, 15, 10)]))
    assert await _incidents(client, staff) == []


async def test_parked_truck_never_alerts(client: AsyncClient, admin: User, staff: User) -> None:
    truck, token, _ = await _setup(client, admin, staff)
    await client.put(
        f"/api/v1/ops/vehicles/{truck}/in-service",
        json={"in_service": False},
        headers=auth_headers(staff),
    )
    await send(client, token, payload([reading(minutes_ago(m), 15.0) for m in (20, 15, 10)]))
    assert await _incidents(client, staff) == []


async def test_offline_incident_links_the_carried_order(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    from datetime import timedelta

    from app.core.time import utcnow

    _, token, order = await _setup(client, admin, staff)
    assert order is not None
    await send(client, token, payload([reading(minutes_ago(5))]))
    await sensors_service.detect_offline(session, utcnow() + timedelta(minutes=60))
    incidents = await _incidents(client, staff)
    assert [x["type"] for x in incidents] == ["offline"]
    assert incidents[0]["order_id"] == order["id"]
    assert incidents[0]["offline_period_id"]
    await sensors_service.detect_offline(session, utcnow() + timedelta(minutes=120))
    assert len(await _incidents(client, staff)) == 1


async def test_acknowledge_then_resolve(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    _, token, _ = await _setup(client, admin, staff)
    await send(client, token, payload([reading(minutes_ago(m), 12.0) for m in (15, 10)]))
    incident_id = (await _incidents(client, staff))[0]["id"]
    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.get(URL, headers=accountant)).status_code == 403

    early = await client.post(
        f"{URL}/{incident_id}/resolve", json={"resolution_note": "x"}, headers=auth_headers(admin)
    )
    assert early.json()["error"]["code"] == "invalid_status_transition"

    ack = await client.post(f"{URL}/{incident_id}/acknowledge", headers=auth_headers(staff))
    assert ack.json()["status"] == "acknowledged"
    assert ack.json()["acknowledged_by_name"] == staff.full_name
    assert (
        await client.post(f"{URL}/{incident_id}/acknowledge", headers=auth_headers(staff))
    ).status_code == 422

    assert (
        await client.post(
            f"{URL}/{incident_id}/resolve",
            json={"resolution_note": "Fixed"},
            headers=auth_headers(staff),
        )
    ).status_code == 403
    assert (
        await client.post(
            f"{URL}/{incident_id}/resolve",
            json={"resolution_note": "  "},
            headers=auth_headers(admin),
        )
    ).status_code == 422
    done = await client.post(
        f"{URL}/{incident_id}/resolve",
        json={"resolution_note": "Door seal replaced"},
        headers=auth_headers(admin),
    )
    assert done.json()["status"] == "resolved"
    assert done.json()["resolution_note"] == "Door seal replaced"
    assert (await client.get(f"{URL}/active", headers=auth_headers(staff))).json() == []

    # a new problem after resolving opens a new incident
    await send(client, token, payload([reading(minutes_ago(m), 12.0) for m in (4, 2)]))
    active = (await client.get(f"{URL}/active", headers=auth_headers(staff))).json()
    assert len(active) == 1


async def test_detail_has_readings_and_route(client: AsyncClient, admin: User, staff: User) -> None:
    _, token, _ = await _setup(client, admin, staff)
    await send(
        client,
        token,
        payload(
            [
                reading(minutes_ago(m), t, lat=-1.9 - m / 1000)
                for m, t in ((30, 5.0), (15, 12.0), (10, 12.5))
            ]
        ),
    )
    incident_id = (await _incidents(client, staff))[0]["id"]
    detail = (await client.get(f"{URL}/{incident_id}", headers=auth_headers(staff))).json()
    assert [r["temperature_c"] for r in detail["readings"]] == [5.0, 12.0, 12.5]
    assert len(detail["positions"]) == 3
    assert detail["reminders"] == []
