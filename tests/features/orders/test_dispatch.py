from httpx import AsyncClient

from app.features.users.models import User
from tests.conftest import auth_headers
from tests.features.clients.conftest import MakeClient, client_headers
from tests.features.orders.conftest import OPS_ORDERS, confirm_body, order_body
from tests.fleet import make_truck


async def _confirmed(client: AsyncClient, staff: User, **overrides: object) -> dict:  # type: ignore[type-arg]
    body = order_body(contact_name="W", contact_phone="0788999000", **overrides)
    order = (await client.post(OPS_ORDERS, json=body, headers=auth_headers(staff))).json()
    r = await client.post(
        f"{OPS_ORDERS}/{order['id']}/status", json=confirm_body(), headers=auth_headers(staff)
    )
    data: dict = r.json()  # type: ignore[type-arg]
    return data


async def test_dispatch_needs_a_truck_then_delivery(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    order = await _confirmed(client, staff)
    url = f"{OPS_ORDERS}/{order['id']}/status"
    h = auth_headers(staff)

    missing = await client.post(url, json={"status": "dispatched"}, headers=h)
    assert missing.json()["error"]["details"]["fields"] == ["vehicle_id"]

    sent = await client.post(url, json={"status": "dispatched", "vehicle_id": truck}, headers=h)
    assert sent.status_code == 200, sent.text
    assert sent.json()["vehicle_plate"] == "RAE451B"
    assert sent.json()["dispatched_at"]

    assert (await client.post(url, json={"status": "cancelled"}, headers=h)).status_code == 422
    done = await client.post(
        url, json={"status": "delivered", "received_by_name": "Jean at the shop"}, headers=h
    )
    assert done.json()["status"] == "delivered"
    assert done.json()["delivered_at"]
    assert done.json()["received_by_name"] == "Jean at the shop"


async def test_cold_chain_goods_need_a_refrigerated_active_truck(
    client: AsyncClient, admin: User, staff: User
) -> None:
    plain = await make_truck(client, admin, "RAB222B", "other")
    retired = await make_truck(client, admin, "RAC333C")
    await client.patch(
        f"/api/v1/ops/vehicles/{retired}", json={"is_active": False}, headers=auth_headers(admin)
    )
    order = await _confirmed(client, staff)
    url = f"{OPS_ORDERS}/{order['id']}/status"
    h = auth_headers(staff)
    assert (
        await client.post(url, json={"status": "dispatched", "vehicle_id": plain}, headers=h)
    ).json()["error"]["code"] == "vehicle_not_cold_chain"
    assert (
        await client.post(url, json={"status": "dispatched", "vehicle_id": retired}, headers=h)
    ).json()["error"]["code"] == "vehicle_inactive"
    other_goods = await _confirmed(
        client, staff, service_type="other", min_temp_c=None, max_temp_c=None
    )
    ok = await client.post(
        f"{OPS_ORDERS}/{other_goods['id']}/status",
        json={"status": "dispatched", "vehicle_id": plain},
        headers=h,
    )
    assert ok.status_code == 200


async def test_truck_can_be_assigned_before_dispatch(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    order = await _confirmed(client, staff)
    h = auth_headers(staff)
    assigned = await client.patch(
        f"{OPS_ORDERS}/{order['id']}", json={"vehicle_id": truck}, headers=h
    )
    assert assigned.json()["vehicle_plate"] == "RAE451B"
    sent = await client.post(
        f"{OPS_ORDERS}/{order['id']}/status", json={"status": "dispatched"}, headers=h
    )
    assert sent.status_code == 200


async def test_client_sees_truck_and_driver_after_dispatch(
    client: AsyncClient, admin: User, staff: User, make_client: MakeClient
) -> None:
    buyer = await make_client()
    truck = await make_truck(client, admin)
    order = (
        await client.post("/api/v1/client/orders", json=order_body(), headers=client_headers(buyer))
    ).json()
    h = auth_headers(staff)
    await client.post(f"{OPS_ORDERS}/{order['id']}/status", json=confirm_body(), headers=h)
    before = (
        await client.get(f"/api/v1/client/orders/{order['id']}", headers=client_headers(buyer))
    ).json()
    assert before["vehicle_plate"] is None
    await client.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "dispatched", "vehicle_id": truck},
        headers=h,
    )
    after = (
        await client.get(f"/api/v1/client/orders/{order['id']}", headers=client_headers(buyer))
    ).json()
    assert (after["vehicle_plate"], after["driver_name"]) == ("RAE451B", "Eric Nshuti")


async def test_orders_by_truck(client: AsyncClient, admin: User, staff: User) -> None:
    truck = await make_truck(client, admin)
    order = await _confirmed(client, staff)
    await client.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "dispatched", "vehicle_id": truck},
        headers=auth_headers(staff),
    )
    listed = (
        await client.get(OPS_ORDERS, params={"vehicle_id": truck}, headers=auth_headers(staff))
    ).json()
    assert [o["id"] for o in listed["items"]] == [order["id"]]
