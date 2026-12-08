import uuid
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
CATEGORY: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _categories(sale_categories: dict[str, str]) -> None:
    CATEGORY.update(sale_categories)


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
        "category_id": CATEGORY["Fresh"],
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


# --- client, category, distance (2026-12-06) --------------------------------------------------

CATEGORIES = "/api/v1/ops/sale-categories"


async def test_category_is_required_and_must_be_in_use(
    client: AsyncClient, admin: User, accountant: User
) -> None:
    truck = await _truck(client, admin)
    h = auth_headers(accountant)
    body = _sale(vehicle_id=truck)
    del body["category_id"]
    assert (await client.post(SALES, json=body, headers=h)).status_code == 422

    unknown = await client.post(
        SALES, json=_sale(vehicle_id=truck, category_id=str(uuid.uuid4())), headers=h
    )
    assert unknown.json()["error"]["details"]["fields"]["category_id"]

    sale = (await client.post(SALES, json=_sale(vehicle_id=truck), headers=h)).json()
    assert (sale["category_id"], sale["category_name"]) == (CATEGORY["Fresh"], "Fresh")

    # deactivated: kept on the old sale (and its corrections), refused on new ones
    off = await client.patch(
        f"{CATEGORIES}/{CATEGORY['Fresh']}", json={"is_active": False}, headers=h
    )
    assert off.json() == {
        "id": CATEGORY["Fresh"],
        "name": "Fresh",
        "is_active": False,
        "sales_count": 1,
    }
    refused = await client.post(SALES, json=_sale(vehicle_id=truck), headers=h)
    assert refused.status_code == 422
    fixed = await client.patch(f"{SALES}/{sale['id']}", json={"amount": 5}, headers=h)
    assert fixed.json()["category_name"] == "Fresh"
    moved = await client.patch(
        f"{SALES}/{sale['id']}", json={"category_id": CATEGORY["Frozen"]}, headers=h
    )
    assert moved.json()["category_name"] == "Frozen"


async def test_admin_and_accountant_manage_categories(
    client: AsyncClient, admin: User, accountant: User, staff: User
) -> None:
    h = auth_headers(accountant)
    names = [c["name"] for c in (await client.get(CATEGORIES, headers=h)).json()]
    assert names == ["Chilled", "Dry", "Fresh", "Frozen"]

    made = await client.post(CATEGORIES, json={"name": "  Pharmaceuticals "}, headers=h)
    assert made.status_code == 201
    assert made.json()["name"] == "Pharmaceuticals"
    dup = await client.post(CATEGORIES, json={"name": "frozen"}, headers=auth_headers(admin))
    assert (dup.status_code, dup.json()["error"]["code"]) == (409, "category_exists")
    renamed = await client.patch(
        f"{CATEGORIES}/{made.json()['id']}", json={"name": "Medicines"}, headers=h
    )
    assert renamed.json()["name"] == "Medicines"
    clash = await client.patch(
        f"{CATEGORIES}/{made.json()['id']}", json={"name": "FRESH"}, headers=h
    )
    assert clash.status_code == 409
    assert (await client.post(CATEGORIES, json={"name": ""}, headers=h)).status_code == 422

    await client.patch(f"{CATEGORIES}/{made.json()['id']}", json={"is_active": False}, headers=h)
    active = [c["name"] for c in (await client.get(CATEGORIES, headers=h)).json()]
    assert "Medicines" not in active
    every = (await client.get(CATEGORIES, params={"include_inactive": True}, headers=h)).json()
    assert "Medicines" in [c["name"] for c in every]

    d = auth_headers(staff)
    assert (await client.get(CATEGORIES, headers=d)).status_code == 403
    assert (await client.post(CATEGORIES, json={"name": "X"}, headers=d)).status_code == 403


async def test_one_off_sale_client_account_typed_name_or_nobody(
    client: AsyncClient, admin: User, make_client: MakeClient
) -> None:
    truck = await _truck(client, admin)
    h = auth_headers(admin)
    buyer = await make_client()
    account = (
        await client.post(SALES, json=_sale(vehicle_id=truck, client_id=str(buyer.id)), headers=h)
    ).json()
    assert account["client_id"] == str(buyer.id)
    assert account["client_name"] == (buyer.company_name or buyer.full_name)
    assert account["client_phone"] == buyer.phone

    typed = (
        await client.post(
            SALES,
            json=_sale(vehicle_id=truck, client_name=" Uwase Grace ", client_phone="0788000123"),
            headers=h,
        )
    ).json()
    assert (typed["client_id"], typed["client_name"], typed["client_phone"]) == (
        None,
        "Uwase Grace",
        "0788000123",
    )
    nobody = (await client.post(SALES, json=_sale(vehicle_id=truck), headers=h)).json()
    assert nobody["client_name"] is None

    both = await client.post(
        SALES,
        json=_sale(vehicle_id=truck, client_id=str(buyer.id), client_name="X"),
        headers=h,
    )
    assert both.status_code == 422
    ghost = await client.post(
        SALES, json=_sale(vehicle_id=truck, client_id=str(uuid.uuid4())), headers=h
    )
    assert ghost.json()["error"]["details"]["fields"]["client_id"]
    phone_only = await client.post(
        SALES, json=_sale(vehicle_id=truck, client_phone="0788"), headers=h
    )
    assert phone_only.status_code == 422

    # correcting: the three client fields sent together replace the client
    switched = await client.patch(
        f"{SALES}/{typed['id']}",
        json={"client_id": str(buyer.id), "client_name": None, "client_phone": None},
        headers=h,
    )
    assert switched.json()["client_id"] == str(buyer.id)
    kept = await client.patch(f"{SALES}/{switched.json()['id']}", json={"amount": 9}, headers=h)
    assert kept.json()["client_id"] == str(buyer.id)

    listed = (await client.get(SALES, params={"client_id": str(buyer.id)}, headers=h)).json()
    assert listed["total"] == 2


async def test_payment_takes_the_order_client(
    client: AsyncClient, admin: User, staff: User, make_client: MakeClient
) -> None:
    h = auth_headers(admin)
    buyer = await make_client()
    with_account = await _confirmed_order(client, staff, buyer)
    paid = (await client.post(SALES, json=_sale(order_id=with_account["id"]), headers=h)).json()
    assert paid["client_id"] == str(buyer.id)

    walk_in = await _confirmed_order(client, staff, None)
    paid = (await client.post(SALES, json=_sale(order_id=walk_in["id"]), headers=h)).json()
    assert (paid["client_id"], paid["client_name"], paid["client_phone"]) == (
        None,
        "Walk-in",
        "+250788999000",  # orders keep phones in international form
    )
    refused = await client.post(
        SALES, json=_sale(order_id=walk_in["id"], client_name="Someone else"), headers=h
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "client_from_order")


async def test_distance_and_category_filter(client: AsyncClient, admin: User) -> None:
    truck = await _truck(client, admin)
    h = auth_headers(admin)
    sale = (
        await client.post(
            SALES, json=_sale(vehicle_id=truck, estimated_distance_km=112.46), headers=h
        )
    ).json()
    assert sale["estimated_distance_km"] == 112.5
    for bad in (0, -3, 5001, "far"):
        r = await client.post(
            SALES, json=_sale(vehicle_id=truck, estimated_distance_km=bad), headers=h
        )
        assert r.status_code == 422, bad
    cleared = await client.patch(
        f"{SALES}/{sale['id']}", json={"estimated_distance_km": None}, headers=h
    )
    assert cleared.json()["estimated_distance_km"] is None

    await client.post(
        SALES, json=_sale(vehicle_id=truck, category_id=CATEGORY["Frozen"]), headers=h
    )
    frozen = (await client.get(SALES, params={"category_id": CATEGORY["Frozen"]}, headers=h)).json()
    assert [s["category_name"] for s in frozen["items"]] == ["Frozen"]
