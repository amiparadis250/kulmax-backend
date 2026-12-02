from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.core.time import business_today
from app.features.clients.models import Client
from app.features.notifications.models import Channel, Notification
from app.features.sales.events import SALE_RECORDED
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.clients.conftest import MakeClient, client_headers
from tests.features.orders.conftest import OPS_ORDERS, confirm_body, order_body

SALES = "/api/v1/ops/sales"
TODAY = business_today().isoformat()


async def _truck(http: AsyncClient, admin: User, plate: str = "RAE451B") -> str:
    r = await http.post(
        "/api/v1/ops/vehicles",
        json={"plate": plate, "type": "cold_chain"},
        headers=auth_headers(admin),
    )
    assert r.status_code == 201
    return str(r.json()["id"])


async def _confirmed_order(
    http: AsyncClient, staff: User, buyer: Client | None, price: int = 300000
) -> dict[str, Any]:
    body = (
        order_body(client_id=str(buyer.id))
        if buyer
        else order_body(contact_name="Walk-in", contact_phone="0788999000")
    )
    order = (await http.post(OPS_ORDERS, json=body, headers=auth_headers(staff))).json()
    r = await http.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json=confirm_body(agreed_price_rwf=price),
        headers=auth_headers(staff),
    )
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()
    return data


def _sale(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "sale_date": TODAY,
        "origin": "Musanze",
        "destination": "Kigali",
        "amount": 100000,
        "payment_method": "mobile_money",
        "payment_reference": "MP123",
    }
    body.update(overrides)
    return body


async def _order(http: AsyncClient, user: User, order_id: str) -> dict[str, Any]:
    data: dict[str, Any] = (
        await http.get(f"{OPS_ORDERS}/{order_id}", headers=auth_headers(user))
    ).json()
    return data


async def test_payments_move_order_from_unpaid_to_overpaid(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser, make_client: MakeClient
) -> None:
    accountant = await make_user(Role.ACCOUNTANT)
    order = await _confirmed_order(client, staff, await make_client())
    assert (order["payment_status"], order["amount_paid_rwf"], order["balance_rwf"]) == (
        "unpaid",
        0,
        300000,
    )
    headers = auth_headers(accountant)

    deposit = await client.post(
        SALES, json=_sale(order_id=order["id"], amount=100000), headers=headers
    )
    assert deposit.status_code == 201, deposit.text
    sale = deposit.json()
    assert sale["order_reference"] == order["reference"]
    assert sale["recorded_by"] == str(accountant.id)
    assert sale["vehicle_id"] is None  # a deposit can come before the truck
    seen = await _order(client, staff, order["id"])
    assert (seen["payment_status"], seen["amount_paid_rwf"], seen["balance_rwf"]) == (
        "partly_paid",
        100000,
        200000,
    )

    await client.post(SALES, json=_sale(order_id=order["id"], amount=200000), headers=headers)
    assert (await _order(client, staff, order["id"]))["payment_status"] == "paid"

    await client.post(SALES, json=_sale(order_id=order["id"], amount=0.5), headers=headers)
    over = await _order(client, staff, order["id"])
    assert over["payment_status"] == "overpaid"
    assert over["balance_rwf"] == -0.5

    payments = (
        await client.get(f"{OPS_ORDERS}/{order['id']}/payments", headers=auth_headers(staff))
    ).json()
    # Same transaction → same created_at, so only the set is checked here (order: sale_date, time).
    assert sorted(p["amount"] for p in payments["items"]) == [0.5, 100000, 200000]


@pytest.mark.parametrize("status", ["pending", "rejected", "cancelled"])
async def test_order_must_be_payable(
    client: AsyncClient, admin: User, staff: User, status: str
) -> None:
    order = (
        await client.post(
            OPS_ORDERS,
            json=order_body(contact_name="W", contact_phone="0788999000"),
            headers=auth_headers(staff),
        )
    ).json()
    if status != "pending":
        await client.post(
            f"{OPS_ORDERS}/{order['id']}/status",
            json={"status": status, "reason": "x"},
            headers=auth_headers(staff),
        )
    r = await client.post(SALES, json=_sale(order_id=order["id"]), headers=auth_headers(admin))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "order_not_payable"


async def test_one_off_sale_needs_a_known_active_truck(client: AsyncClient, admin: User) -> None:
    headers = auth_headers(admin)
    missing = await client.post(SALES, json=_sale(), headers=headers)
    assert missing.status_code == 422
    assert "vehicle_id" in missing.json()["error"]["details"]["fields"]
    unknown = await client.post(
        SALES, json=_sale(vehicle_id="00000000-0000-0000-0000-000000000000"), headers=headers
    )
    assert unknown.status_code == 404
    truck = await _truck(client, admin)
    ok = await client.post(SALES, json=_sale(vehicle_id=truck), headers=headers)
    assert ok.status_code == 201
    assert ok.json()["vehicle_plate"] == "RAE451B"
    assert ok.json()["order_id"] is None
    await client.patch(f"/api/v1/ops/vehicles/{truck}", json={"is_active": False}, headers=headers)
    retired = await client.post(SALES, json=_sale(vehicle_id=truck), headers=headers)
    assert retired.json()["error"]["code"] == "vehicle_inactive"


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": 0},
        {"amount": -5},
        {"amount": "abc"},
        {"payment_method": "bitcoin"},
        {"sale_date": (business_today() + timedelta(days=1)).isoformat()},
        {"recorded_by": "00000000-0000-0000-0000-000000000000"},
        {"origin": " "},
    ],
)
async def test_sale_is_validated(
    client: AsyncClient, admin: User, overrides: dict[str, Any]
) -> None:
    truck = await _truck(client, admin)
    r = await client.post(
        SALES, json=_sale(vehicle_id=truck, **overrides), headers=auth_headers(admin)
    )
    assert r.status_code == 422, r.text


async def test_amount_round_trips_exactly(client: AsyncClient, admin: User) -> None:
    truck = await _truck(client, admin)
    sale = (
        await client.post(
            SALES, json=_sale(vehicle_id=truck, amount=123456.78), headers=auth_headers(admin)
        )
    ).json()
    again = (await client.get(f"{SALES}/{sale['id']}", headers=auth_headers(admin))).json()
    assert again["amount"] == 123456.78


async def test_dispatcher_cannot_touch_sales_but_sees_order_payments(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await _truck(client, admin)
    sale = (
        await client.post(SALES, json=_sale(vehicle_id=truck), headers=auth_headers(admin))
    ).json()
    h = auth_headers(staff)
    assert (await client.get(SALES, headers=h)).status_code == 403
    assert (await client.post(SALES, json=_sale(vehicle_id=truck), headers=h)).status_code == 403
    assert (await client.get(f"{SALES}/{sale['id']}", headers=h)).status_code == 403
    assert (
        await client.patch(f"{SALES}/{sale['id']}", json={"amount": 1}, headers=h)
    ).status_code == 403


async def test_list_filters_and_total(client: AsyncClient, admin: User, staff: User) -> None:
    truck_a, truck_b = (
        await _truck(client, admin, "RAA111A"),
        await _truck(client, admin, "RAB222B"),
    )
    order = await _confirmed_order(client, staff, None)
    h = auth_headers(admin)
    yesterday = (business_today() - timedelta(days=1)).isoformat()
    await client.post(
        SALES,
        json=_sale(vehicle_id=truck_a, amount=1000, sale_date=yesterday, payment_method="cash"),
        headers=h,
    )
    await client.post(SALES, json=_sale(vehicle_id=truck_b, amount=2000), headers=h)
    await client.post(SALES, json=_sale(order_id=order["id"], amount=4000), headers=h)

    every = (await client.get(SALES, params={"limit": 1}, headers=h)).json()
    assert every["total"] == 3
    assert every["total_amount"] == 7000  # for the whole filter, not just the page
    assert len(every["items"]) == 1
    assert (await client.get(SALES, params={"vehicle_id": truck_a}, headers=h)).json()[
        "total_amount"
    ] == 1000
    assert (await client.get(SALES, params={"order_id": order["id"]}, headers=h)).json()[
        "total_amount"
    ] == 4000
    assert (await client.get(SALES, params={"payment_method": "cash"}, headers=h)).json()[
        "total"
    ] == 1
    assert (await client.get(SALES, params={"from": TODAY}, headers=h)).json()["total"] == 2
    assert (await client.get(SALES, params={"to": yesterday}, headers=h)).json()["total"] == 1


async def test_editing_a_wrong_sale_keeps_order_totals_right(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    accountant = await make_user(Role.ACCOUNTANT, full_name="Diane Accounts")
    h = auth_headers(accountant)
    a = await _confirmed_order(client, staff, None, price=300000)
    b = await _confirmed_order(client, staff, None, price=500000)
    sale = (await client.post(SALES, json=_sale(order_id=a["id"], amount=100000), headers=h)).json()

    fixed = await client.patch(
        f"{SALES}/{sale['id']}", json={"amount": 150000, "payment_reference": "MP999"}, headers=h
    )
    assert fixed.status_code == 200
    assert fixed.json()["edited_by_name"] == "Diane Accounts"
    assert fixed.json()["edited_at"]
    assert (await _order(client, staff, a["id"]))["amount_paid_rwf"] == 150000

    moved = await client.patch(f"{SALES}/{sale['id']}", json={"order_id": b["id"]}, headers=h)
    assert moved.json()["order_reference"] == b["reference"]
    assert (await _order(client, staff, a["id"]))["amount_paid_rwf"] == 0
    assert (await _order(client, staff, b["id"]))["amount_paid_rwf"] == 150000

    truck = await _truck(client, admin)
    unlink_no_truck = await client.patch(
        f"{SALES}/{sale['id']}", json={"order_id": None}, headers=h
    )
    assert unlink_no_truck.status_code == 422  # a one-off sale needs a truck
    unlinked = await client.patch(
        f"{SALES}/{sale['id']}", json={"order_id": None, "vehicle_id": truck}, headers=h
    )
    assert unlinked.status_code == 200
    assert (await _order(client, staff, b["id"]))["payment_status"] == "unpaid"

    bad = await client.patch(f"{SALES}/{sale['id']}", json={"amount": None}, headers=h)
    assert bad.status_code == 422


async def test_to_collect_filter_uses_real_payments(
    client: AsyncClient, admin: User, staff: User, make_client: MakeClient
) -> None:
    unpaid = await _confirmed_order(client, staff, None)
    partly = await _confirmed_order(client, staff, None)
    paid = await _confirmed_order(client, staff, None)
    h = auth_headers(admin)
    await client.post(SALES, json=_sale(order_id=partly["id"], amount=1000), headers=h)
    await client.post(SALES, json=_sale(order_id=paid["id"], amount=300000), headers=h)

    def ids(params: Any) -> Any:
        return client.get(OPS_ORDERS, params=params, headers=h)

    owing = {
        o["id"]
        for o in (
            await ids([("payment_status", "unpaid"), ("payment_status", "partly_paid")])
        ).json()["items"]
    }
    assert owing == {unpaid["id"], partly["id"]}
    assert {o["id"] for o in (await ids({"payment_status": "paid"})).json()["items"]} == {
        paid["id"]
    }


async def test_client_sees_payments_and_gets_a_queued_email(
    client: AsyncClient, admin: User, staff: User, make_client: MakeClient, session: AsyncSession
) -> None:
    buyer = await make_client(full_name="Aline Uwase")
    other = await make_client()
    order = await _confirmed_order(client, staff, buyer)
    seen_events: list[Any] = []

    async def capture(e: Any) -> None:
        seen_events.append(e)

    events.subscribe(SALE_RECORDED)(capture)
    try:
        await client.post(
            SALES, json=_sale(order_id=order["id"], amount=100000), headers=auth_headers(admin)
        )
    finally:
        events.unsubscribe(SALE_RECORDED, capture)
    assert seen_events[0].client_id == buyer.id

    mine = (
        await client.get(f"/api/v1/client/orders/{order['id']}", headers=client_headers(buyer))
    ).json()
    assert (mine["amount_paid_rwf"], mine["balance_rwf"], mine["payment_status"]) == (
        100000,
        200000,
        "partly_paid",
    )
    payments = (
        await client.get(
            f"/api/v1/client/orders/{order['id']}/payments", headers=client_headers(buyer)
        )
    ).json()
    assert payments["items"][0]["amount"] == 100000
    assert "recorded_by" not in payments["items"][0]
    assert (
        await client.get(
            f"/api/v1/client/orders/{order['id']}/payments", headers=client_headers(other)
        )
    ).status_code == 404

    email = (
        await session.execute(select(Notification).where(Notification.channel == Channel.EMAIL))
    ).scalar_one()
    assert email.status == "queued"
    assert email.template == "payment_received"
    assert email.recipient_address == buyer.email
    assert order["reference"] in (email.subject or "")
    assert "RWF 200,000" in email.message


async def test_pending_order_hides_payment_fields_from_client(
    client: AsyncClient, make_client: MakeClient
) -> None:
    buyer = await make_client()
    order = (
        await client.post("/api/v1/client/orders", json=order_body(), headers=client_headers(buyer))
    ).json()
    assert (order["amount_paid_rwf"], order["balance_rwf"], order["payment_status"]) == (
        None,
        None,
        None,
    )


async def test_client_money_uses_real_payments(
    client: AsyncClient, admin: User, staff: User, make_client: MakeClient
) -> None:
    buyer = await make_client()
    order = await _confirmed_order(client, staff, buyer, price=300000)
    await client.post(
        SALES, json=_sale(order_id=order["id"], amount=100000), headers=auth_headers(admin)
    )
    detail = (
        await client.get(f"/api/v1/ops/clients/{buyer.id}", headers=auth_headers(admin))
    ).json()
    assert detail["totals"] == {
        "ordered_rwf": 300000,
        "paid_rwf": 100000,
        "owed_rwf": 0,
        "open_rwf": 200000,
    }
