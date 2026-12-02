import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import business_today
from app.features.clients.models import ClientType
from app.features.orders.models import Order
from app.features.users.models import User
from tests.conftest import auth_headers
from tests.features.clients.conftest import MakeClient, client_headers
from tests.features.orders.conftest import (
    CLIENT_ORDERS,
    OPS_ORDERS,
    confirm_body,
    order_body,
    yesterday,
)


async def _create(http: AsyncClient, headers: dict[str, str], **overrides: Any) -> dict[str, Any]:
    response = await http.post(CLIENT_ORDERS, json=order_body(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def test_verified_client_creates_pending_order_with_prefilled_contact(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client(
        client_type=ClientType.BUSINESS, company_name="Kivu Dairy", full_name="Aline Uwase"
    )
    headers = client_headers(me)

    first = await _create(client, headers)
    second = await _create(client, headers)

    year = business_today().year
    assert first["reference"] == f"ORD-{year}-0001"
    assert second["reference"] == f"ORD-{year}-0002"
    assert first["status"] == "pending"
    assert first["contact_name"] == "Aline Uwase"
    assert first["company_name"] == "Kivu Dairy"
    assert first["contact_phone"] == "+250788123456"
    assert first["min_temp_c"] == 2
    assert first["max_temp_c"] == 8
    assert [line["position"] for line in first["lines"]] == [1, 2]
    assert first["goods_summary"] == "Fresh milk in cans (1,200 L) +1 more"
    assert first["agreed_price_rwf"] is None
    for hidden in (
        "internal_notes",
        "created_by_staff_id",
        "vehicle_id",
        "source",
    ):
        assert hidden not in first
    # Payment fields exist for clients (Phase 3) but stay empty until the price is shown.
    assert first["payment_status"] is None


async def test_unverified_client_cannot_order(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client(verified=False)
    response = await client.post(CLIENT_ORDERS, json=order_body(), headers=client_headers(me))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "email_not_verified"


async def test_deactivated_client_is_refused(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client(active=False)
    response = await client.post(CLIENT_ORDERS, json=order_body(), headers=client_headers(me))
    assert response.status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "confirmed"},
        {"agreed_price_rwf": 1000},
        {"internal_notes": "x"},
        {"driver_name": "x"},
        {"lines": []},
        {"min_temp_c": None, "max_temp_c": None},
        {"min_temp_c": 8, "max_temp_c": 2},
        {"min_temp_c": -60},
        {"requested_collection_date": yesterday()},
        {"pickup_location": "  "},
    ],
)
async def test_client_create_is_validated(
    client: AsyncClient, make_client: MakeClient, overrides: dict[str, Any]
) -> None:
    me = await make_client()
    response = await client.post(
        CLIENT_ORDERS, json=order_body(**overrides), headers=client_headers(me)
    )
    assert response.status_code == 422, response.text


async def test_other_goods_have_no_limits(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client()
    order = await _create(client, client_headers(me), service_type="other")
    assert order["min_temp_c"] is None
    assert order["max_temp_c"] is None


async def test_client_lists_views_edits_and_cancels_own_pending_order(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    headers = client_headers(me)
    order = await _create(client, headers)

    listed = (await client.get(CLIENT_ORDERS, headers=headers)).json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == order["id"]
    assert listed["items"][0]["unread_messages"] == 0

    edited = await client.patch(
        f"{CLIENT_ORDERS}/{order['id']}",
        json={"destination": "Huye", "lines": [{"description": "Cheese", "quantity": "5 boxes"}]},
        headers=headers,
    )
    assert edited.status_code == 200
    assert edited.json()["destination"] == "Huye"
    assert edited.json()["goods_summary"] == "Cheese (5 boxes)"

    cancelled = await client.post(
        f"{CLIENT_ORDERS}/{order['id']}/cancel", json={"reason": "Changed plans"}, headers=headers
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["cancellation_reason"] == "Changed plans"

    again = await client.patch(
        f"{CLIENT_ORDERS}/{order['id']}", json={"destination": "Rubavu"}, headers=headers
    )
    assert again.status_code == 422
    assert again.json()["error"]["code"] == "order_not_editable"


async def test_client_cannot_touch_another_clients_order(
    client: AsyncClient, make_client: MakeClient
) -> None:
    alice, bob = await make_client(), await make_client()
    order = await _create(client, client_headers(alice))
    bob_headers = client_headers(bob)
    url = f"{CLIENT_ORDERS}/{order['id']}"

    assert (await client.get(url, headers=bob_headers)).status_code == 404
    assert (
        await client.patch(url, json={"destination": "X"}, headers=bob_headers)
    ).status_code == 404
    assert (await client.post(f"{url}/cancel", json={}, headers=bob_headers)).status_code == 404
    assert (await client.get(CLIENT_ORDERS, headers=bob_headers)).json()["total"] == 0


async def test_price_shows_after_confirm_and_client_cannot_cancel_confirmed(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client()
    headers = client_headers(me)
    order = await _create(client, headers)

    confirm = await client.post(
        f"{OPS_ORDERS}/{order['id']}/status", json=confirm_body(), headers=auth_headers(staff)
    )
    assert confirm.status_code == 200, confirm.text

    seen = (await client.get(f"{CLIENT_ORDERS}/{order['id']}", headers=headers)).json()
    assert seen["status"] == "confirmed"
    assert seen["agreed_price_rwf"] == 450000
    assert seen["collection_date"] is not None
    assert seen["driver_name"] is None  # only once dispatched (Phase 5)

    cancel = await client.post(f"{CLIENT_ORDERS}/{order['id']}/cancel", headers=headers)
    assert cancel.status_code == 422
    assert cancel.json()["error"]["code"] == "invalid_status_transition"


async def test_client_sees_rejection_reason(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client()
    headers = client_headers(me)
    order = await _create(client, headers)
    await client.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "rejected", "reason": "No truck free that day"},
        headers=auth_headers(staff),
    )
    seen = (await client.get(f"{CLIENT_ORDERS}/{order['id']}", headers=headers)).json()
    assert seen["status"] == "rejected"
    assert seen["rejection_reason"] == "No truck free that day"
    assert seen["agreed_price_rwf"] is None


async def test_client_list_filters_by_status(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client()
    headers = client_headers(me)
    first = await _create(client, headers)
    await _create(client, headers)
    await client.post(f"{CLIENT_ORDERS}/{first['id']}/cancel", headers=headers)

    pending = (
        await client.get(CLIENT_ORDERS, params={"status": "pending"}, headers=headers)
    ).json()
    assert pending["total"] == 1


async def test_audiences_are_separate(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client()
    assert (await client.get(OPS_ORDERS, headers=client_headers(me))).status_code == 401
    assert (await client.get(CLIENT_ORDERS, headers=auth_headers(staff))).status_code == 401


async def test_unchanged_past_date_does_not_block_other_edits(
    client: AsyncClient, make_client: MakeClient, session: AsyncSession
) -> None:
    me = await make_client()
    headers = client_headers(me)
    order = await _create(client, headers)
    row = await session.get(Order, uuid.UUID(order["id"]))
    row.requested_collection_date = business_today() - timedelta(days=2)
    await session.commit()
    old = row.requested_collection_date.isoformat()

    same = await client.patch(
        f"{CLIENT_ORDERS}/{order['id']}",
        json={"requested_collection_date": old, "destination": "Huye"},
        headers=headers,
    )
    assert same.status_code == 200, same.text
    moved = await client.patch(
        f"{CLIENT_ORDERS}/{order['id']}",
        json={"requested_collection_date": yesterday()},
        headers=headers,
    )
    assert moved.json()["error"]["code"] == "date_in_past"
