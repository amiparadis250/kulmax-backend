"""Incidents (incidents.md, Phase 5 contract): keyed by truck and order; No data check."""

from datetime import timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.core.time import utcnow
from app.features.incidents import service as incidents_service
from app.features.incidents.events import INCIDENT_RECOVERED
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.orders.conftest import OPS_ORDERS
from tests.fleet import (
    backdate_dispatch,
    dispatched_order,
    make_api_key,
    make_truck,
    minutes_ago,
    payload,
    reading,
    send,
)

URL = "/api/v1/ops/incidents"


async def _setup(
    client: AsyncClient,
    session: AsyncSession,
    admin: User,
    staff: User,
    *,
    dispatch: bool = True,
) -> tuple[str, str, dict[str, Any] | None]:
    """A truck on a cold-chain trip that left an hour ago, and a live gateway key."""
    truck = await make_truck(client, admin)
    key = await make_api_key(client, admin)
    order = await dispatched_order(client, staff, truck) if dispatch else None
    if order is not None:
        await backdate_dispatch(session, order["id"], 60)
    return truck, key, order


async def _incidents(client: AsyncClient, user: User, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (
        await client.get(URL, params=params, headers=auth_headers(user))
    ).json()["items"]
    return items


async def test_two_high_readings_open_one_incident_with_order_and_position(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, token, order = await _setup(client, session, admin, staff)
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


async def test_low_and_equal_to_limit(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, token, _ = await _setup(client, session, admin, staff)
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


async def test_empty_truck_never_alerts(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, token, _ = await _setup(client, session, admin, staff, dispatch=False)
    await send(client, token, payload([reading(minutes_ago(m), 15.0) for m in (20, 15, 10)]))
    assert await _incidents(client, staff) == []


async def test_parked_truck_never_alerts(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    truck, token, _ = await _setup(client, session, admin, staff)
    await client.put(
        f"/api/v1/ops/vehicles/{truck}/in-service",
        json={"in_service": False},
        headers=auth_headers(staff),
    )
    await send(client, token, payload([reading(minutes_ago(m), 15.0) for m in (20, 15, 10)]))
    assert await _incidents(client, staff) == []


async def test_no_data_opens_when_a_truck_on_a_trip_goes_quiet(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, token, order = await _setup(client, session, admin, staff)
    assert order is not None
    await send(client, token, payload([reading(minutes_ago(2))]))
    assert await incidents_service.check_no_data(session) == []  # data 2 minutes ago: fine

    later = utcnow() + timedelta(minutes=3.5)  # 5.5 minutes after the last reading
    opened = await incidents_service.check_no_data(session, later)
    assert len(opened) == 1
    incidents = await _incidents(client, staff)
    assert [x["type"] for x in incidents] == ["offline"]
    assert incidents[0]["order_id"] == order["id"]
    assert incidents[0]["recovered_at"] is None
    # still quiet: no second incident
    assert await incidents_service.check_no_data(session, later + timedelta(minutes=5)) == []

    # data again: noted on the incident, which stays open for a person to resolve
    await send(client, token, payload([reading(minutes_ago(-4.5))]))
    again = (await _incidents(client, staff))[0]
    assert again["recovered_at"] is not None
    assert again["status"] == "open"


async def test_no_data_when_nothing_arrives_after_dispatch(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    truck = await make_truck(client, admin)
    order = await dispatched_order(client, staff, truck)
    assert await incidents_service.check_no_data(session) == []  # just left
    await backdate_dispatch(session, order["id"], 11)
    opened = await incidents_service.check_no_data(session)
    assert [str(i.order_id) for i in opened] == [order["id"]]


async def test_no_data_ignores_empty_and_parked_trucks(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    await make_truck(client, admin, "RAD220C")  # empty: never expected to send
    parked, _, order = await _setup(client, session, admin, staff)
    assert order is not None
    await client.put(
        f"/api/v1/ops/vehicles/{parked}/in-service",
        json={"in_service": False},
        headers=auth_headers(staff),
    )
    assert await incidents_service.check_no_data(session, utcnow() + timedelta(hours=1)) == []


async def test_acknowledge_then_resolve(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser, session: AsyncSession
) -> None:
    _, token, _ = await _setup(client, session, admin, staff)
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


async def test_detail_has_readings_and_route(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, token, _ = await _setup(client, session, admin, staff)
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


# --- Phase 5b: time-based rules, recovery, settings, delivery ---------------------------------


async def test_out_of_range_for_less_than_three_minutes_is_not_an_incident(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, key, _ = await _setup(client, session, admin, staff)
    # Readings every 30 s, too warm for 2.5 minutes, then back in range.
    times = [6, 5.5, 5, 4.5, 4, 3.5]
    await send(client, key, payload([reading(minutes_ago(m), 9.5) for m in times]))
    await send(client, key, payload([reading(minutes_ago(3), 6.0)]))
    assert await _incidents(client, staff) == []


async def test_three_minutes_out_of_range_opens_at_the_reading_that_completes_it(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, key, _ = await _setup(client, session, admin, staff)
    times = [10, 9.5, 9, 8.5, 8, 7.5, 7]  # 3 minutes at one reading every 30 s
    await send(
        client, key, payload([reading(minutes_ago(m), 9.0 + i / 10) for i, m in enumerate(times)])
    )
    [incident] = await _incidents(client, staff)
    assert incident["type"] == "high"
    assert incident["peak_temperature_c"] == 9.6


async def test_door_open_and_cooling_off(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, key, _ = await _setup(client, session, admin, staff)
    # Door open for 4 minutes: not yet (5-minute rule); cooling off for 2 minutes: yes.
    await send(
        client,
        key,
        payload(
            [
                reading(minutes_ago(m), 5.0, door=True, cooling_on=m > 12)
                for m in (14, 13, 12, 11, 10)
            ]
        ),
    )
    assert [x["type"] for x in await _incidents(client, staff)] == ["cooling_off"]
    await send(client, key, payload([reading(minutes_ago(9), 5.0, door=True, cooling_on=True)]))
    types = sorted(x["type"] for x in await _incidents(client, staff))
    assert types == ["cooling_off", "door_open"]


async def test_back_in_range_marks_recovered_and_bad_again_clears_it(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, key, _ = await _setup(client, session, admin, staff)
    seen: list[Any] = []

    async def capture(e: Any) -> None:
        seen.append(e)

    events.subscribe(INCIDENT_RECOVERED)(capture)
    try:
        await send(client, key, payload([reading(minutes_ago(m), 11.0) for m in (20, 15)]))
        await send(client, key, payload([reading(minutes_ago(10), 5.0)]))
    finally:
        events.unsubscribe(INCIDENT_RECOVERED, capture)
    [incident] = await _incidents(client, staff)
    assert incident["recovered_at"] is not None
    assert incident["status"] == "open"  # a person still resolves it
    assert [(e.type, str(e.incident_id)) for e in seen] == [("high", incident["id"])]

    await send(client, key, payload([reading(minutes_ago(5), 12.0)]))
    [again] = await _incidents(client, staff)
    assert again["recovered_at"] is None
    assert again["peak_temperature_c"] == 12.0


async def test_settings_change_the_rules(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession, make_user: MakeUser
) -> None:
    h = auth_headers(admin)
    defaults = (await client.get(f"{URL}/settings", headers=h)).json()
    assert defaults == {
        "out_of_range_minutes": 3,
        "no_data_minutes": 5,
        "first_data_minutes": 10,
        "door_open_minutes": 5,
        "cooling_off_minutes": 2,
    }
    r = await client.put(f"{URL}/settings", json={"out_of_range_minutes": 10}, headers=h)
    assert r.json()["out_of_range_minutes"] == 10
    assert r.json()["no_data_minutes"] == 5
    assert (
        await client.put(f"{URL}/settings", json={"no_data_minutes": 0}, headers=h)
    ).status_code == 422
    for role in (Role.STAFF, Role.ACCOUNTANT):
        other = auth_headers(await make_user(role))
        assert (await client.get(f"{URL}/settings", headers=other)).status_code == 403

    _, key, _ = await _setup(client, session, admin, staff)
    await send(client, key, payload([reading(minutes_ago(m), 11.0) for m in (20, 15)]))
    assert await _incidents(client, staff) == []  # 5 minutes < 10
    await send(client, key, payload([reading(minutes_ago(9), 11.0)]))
    assert [x["type"] for x in await _incidents(client, staff)] == ["high"]


async def test_delivery_closes_no_data_but_not_temperature_incidents(
    client: AsyncClient, admin: User, staff: User, session: AsyncSession
) -> None:
    _, key, order = await _setup(client, session, admin, staff)
    assert order is not None
    await send(client, key, payload([reading(minutes_ago(m), 11.0) for m in (30, 25)]))
    await incidents_service.check_no_data(session)  # last reading 25 minutes ago
    assert sorted(x["type"] for x in await _incidents(client, staff)) == ["high", "offline"]

    r = await client.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "delivered"},
        headers=auth_headers(staff),
    )
    assert r.status_code == 200, r.text
    by_type = {x["type"]: x for x in await _incidents(client, staff)}
    assert by_type["offline"]["status"] == "resolved"
    assert by_type["offline"]["resolution_note"] == "Closed automatically: the order was delivered."
    assert by_type["offline"]["resolved_by"] is None
    assert by_type["high"]["status"] == "open"
