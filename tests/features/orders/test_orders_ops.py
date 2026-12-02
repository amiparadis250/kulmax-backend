import asyncio
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.time import business_today
from app.features.clients.models import ClientType
from app.features.orders.events import ORDER_CREATED, ORDER_STATUS_CHANGED
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.clients.conftest import MakeClient
from tests.features.orders.conftest import (
    OPS_ORDERS,
    confirm_body,
    order_body,
    staff_order,
    tomorrow,
    yesterday,
)


async def _status(http: AsyncClient, user: User, order_id: str, body: dict[str, Any]) -> Any:
    return await http.post(f"{OPS_ORDERS}/{order_id}/status", json=body, headers=auth_headers(user))


async def test_staff_creates_for_existing_client_with_prefill(
    client: AsyncClient, staff: User, make_client: MakeClient
) -> None:
    buyer = await make_client(
        client_type=ClientType.BUSINESS, company_name="Akagera Pharma", full_name="Diane M"
    )
    response = await client.post(
        OPS_ORDERS,
        json=order_body(client_id=str(buyer.id), internal_notes="Good payer"),
        headers=auth_headers(staff),
    )
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["source"] == "staff"
    assert order["created_by_staff_id"] == str(staff.id)
    assert order["contact_name"] == "Diane M"
    assert order["company_name"] == "Akagera Pharma"
    assert order["internal_notes"] == "Good payer"
    assert order["client"]["type"] == "business"
    assert order["payment_status"] == "unpaid"
    assert order["amount_paid_rwf"] == 0
    assert order["balance_rwf"] is None


async def test_staff_creates_walk_in_order_and_contact_is_required(
    client: AsyncClient, staff: User
) -> None:
    order = await staff_order(client, staff)
    assert order["client_id"] is None
    assert order["client"] is None
    assert order["contact_phone"] == "+250788999000"

    missing = await client.post(OPS_ORDERS, json=order_body(), headers=auth_headers(staff))
    assert missing.status_code == 422
    assert set(missing.json()["error"]["details"]["fields"]) == {"contact_name", "contact_phone"}


async def test_unknown_client_is_404(client: AsyncClient, staff: User) -> None:
    response = await client.post(
        OPS_ORDERS,
        json=order_body(client_id="00000000-0000-0000-0000-000000000000"),
        headers=auth_headers(staff),
    )
    assert response.status_code == 404


async def test_confirm_requires_date_driver_price_and_limits(
    client: AsyncClient, staff: User
) -> None:
    order = await staff_order(client, staff)

    missing = await _status(client, staff, order["id"], {"status": "confirmed"})
    assert missing.status_code == 422
    body = missing.json()["error"]
    assert body["code"] == "missing_fields"
    assert set(body["details"]["fields"]) == {
        "collection_date",
        "driver_name",
        "driver_phone",
        "agreed_price_rwf",
    }

    past = await _status(client, staff, order["id"], confirm_body(collection_date=yesterday()))
    assert past.status_code == 422
    assert past.json()["error"]["code"] == "date_in_past"

    ok = await _status(client, staff, order["id"], confirm_body(min_temp_c=0, max_temp_c=4))
    assert ok.status_code == 200, ok.text
    confirmed = ok.json()
    assert confirmed["status"] == "confirmed"
    assert confirmed["confirmed_at"]
    assert confirmed["agreed_price_rwf"] == 450000
    assert confirmed["balance_rwf"] == 450000
    assert confirmed["driver_phone"] == "+250788111222"
    assert (confirmed["min_temp_c"], confirmed["max_temp_c"]) == (0, 4)


async def test_reject_needs_reason(client: AsyncClient, staff: User) -> None:
    order = await staff_order(client, staff)
    missing = await _status(client, staff, order["id"], {"status": "rejected"})
    assert missing.json()["error"]["code"] == "missing_fields"
    ok = await _status(client, staff, order["id"], {"status": "rejected", "reason": "Too far"})
    assert ok.json()["status"] == "rejected"
    assert ok.json()["rejection_reason"] == "Too far"


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ([], "dispatched"),
        ([], "delivered"),
        (["confirmed"], "delivered"),
        (["confirmed"], "pending"),
        (["rejected"], "confirmed"),
        (["cancelled"], "pending"),
    ],
)
async def test_invalid_transitions_explain_what_is_allowed(
    client: AsyncClient, staff: User, path: list[str], target: str
) -> None:
    order = await staff_order(client, staff)
    for step in path:
        body = confirm_body() if step == "confirmed" else {"status": step, "reason": "r"}
        assert (await _status(client, staff, order["id"], body)).status_code == 200
    response = await _status(client, staff, order["id"], {"status": target, "reason": "r"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_status_transition"
    assert error["details"]["to"] == target
    assert "allowed" in error["details"]


async def test_staff_cancels_confirmed_order(client: AsyncClient, staff: User) -> None:
    order = await staff_order(client, staff)
    await _status(client, staff, order["id"], confirm_body())
    response = await _status(
        client, staff, order["id"], {"status": "cancelled", "reason": "Client asked"}
    )
    assert response.json()["status"] == "cancelled"
    assert response.json()["cancellation_reason"] == "Client asked"


async def test_price_change_after_confirm_is_admin_only(
    client: AsyncClient, staff: User, admin: User
) -> None:
    order = await staff_order(client, staff)
    await _status(client, staff, order["id"], confirm_body())
    url = f"{OPS_ORDERS}/{order['id']}"

    denied = await client.patch(url, json={"agreed_price_rwf": 500000}, headers=auth_headers(staff))
    assert denied.status_code == 403

    ok = await client.patch(url, json={"agreed_price_rwf": 500000}, headers=auth_headers(admin))
    assert ok.status_code == 200
    assert ok.json()["agreed_price_rwf"] == 500000

    await _status(client, staff, order["id"], {"status": "cancelled"})
    closed = await client.patch(url, json={"agreed_price_rwf": 1}, headers=auth_headers(admin))
    assert closed.status_code == 422
    assert closed.json()["error"]["code"] == "order_not_editable"


async def test_staff_edits_and_limit_rules(client: AsyncClient, staff: User) -> None:
    order = await staff_order(client, staff)
    url = f"{OPS_ORDERS}/{order['id']}"
    headers = auth_headers(staff)

    edited = await client.patch(
        url, json={"internal_notes": "Call first", "max_temp_c": 6}, headers=headers
    )
    assert edited.status_code == 200
    assert edited.json()["max_temp_c"] == 6

    bad = await client.patch(url, json={"min_temp_c": 7}, headers=headers)
    assert bad.status_code == 422

    other = await client.patch(url, json={"service_type": "other"}, headers=headers)
    assert other.json()["min_temp_c"] is None

    past = await client.patch(url, json={"requested_collection_date": yesterday()}, headers=headers)
    assert past.json()["error"]["code"] == "date_in_past"

    await _status(client, staff, order["id"], confirm_body())
    cleared = await client.patch(url, json={"driver_name": None}, headers=headers)
    assert cleared.status_code == 422

    moved = await client.patch(
        url, json={"collection_date": tomorrow(), "pickup_location": "Rubavu"}, headers=headers
    )
    assert moved.status_code == 200


async def test_unknown_truck_is_404(client: AsyncClient, staff: User) -> None:
    order = await staff_order(client, staff)
    response = await client.patch(
        f"{OPS_ORDERS}/{order['id']}",
        json={"vehicle_id": "00000000-0000-0000-0000-000000000000"},
        headers=auth_headers(staff),
    )
    assert response.status_code == 404


async def test_accountant_reads_but_cannot_change(
    client: AsyncClient, staff: User, make_user: MakeUser
) -> None:
    from app.core.roles import Role

    accountant = await make_user(Role.ACCOUNTANT)
    order = await staff_order(client, staff)
    headers = auth_headers(accountant)

    assert (await client.get(OPS_ORDERS, headers=headers)).status_code == 200
    assert (await client.get(f"{OPS_ORDERS}/{order['id']}", headers=headers)).status_code == 200
    assert (await client.post(OPS_ORDERS, json=order_body(), headers=headers)).status_code == 403
    assert (
        await client.patch(
            f"{OPS_ORDERS}/{order['id']}", json={"internal_notes": "x"}, headers=headers
        )
    ).status_code == 403
    assert (await _status(client, accountant, order["id"], confirm_body())).status_code == 403


async def test_list_filters_and_search(
    client: AsyncClient, staff: User, make_client: MakeClient
) -> None:
    buyer = await make_client()
    headers = auth_headers(staff)
    a = await staff_order(client, staff, service_type="other")
    b = (
        await client.post(OPS_ORDERS, json=order_body(client_id=str(buyer.id)), headers=headers)
    ).json()
    await _status(client, staff, b["id"], confirm_body())

    def ids(resp: Any) -> set[str]:
        return {o["id"] for o in resp.json()["items"]}

    assert ids(await client.get(OPS_ORDERS, params={"status": "confirmed"}, headers=headers)) == {
        b["id"]
    }
    assert ids(
        await client.get(
            OPS_ORDERS, params=[("status", "pending"), ("status", "confirmed")], headers=headers
        )
    ) == {a["id"], b["id"]}
    assert ids(await client.get(OPS_ORDERS, params={"service_type": "other"}, headers=headers)) == {
        a["id"]
    }
    assert ids(
        await client.get(OPS_ORDERS, params={"client_id": str(buyer.id)}, headers=headers)
    ) == {b["id"]}
    assert ids(await client.get(OPS_ORDERS, params={"q": b["reference"]}, headers=headers)) == {
        b["id"]
    }
    assert ids(
        await client.get(OPS_ORDERS, params={"collection_from": tomorrow()}, headers=headers)
    ) == {b["id"]}
    today = business_today().isoformat()
    assert (
        len(ids(await client.get(OPS_ORDERS, params={"from": today, "to": today}, headers=headers)))
        == 2
    )
    assert (
        ids(await client.get(OPS_ORDERS, params={"payment_status": "paid"}, headers=headers))
        == set()
    )
    assert (
        len(ids(await client.get(OPS_ORDERS, params={"payment_status": "unpaid"}, headers=headers)))
        == 2
    )


async def test_events_published(client: AsyncClient, staff: User) -> None:
    seen: list[tuple[str, Any]] = []

    async def created(e: Any) -> None:
        seen.append(("created", e))

    async def changed(e: Any) -> None:
        seen.append(("changed", e))

    events.subscribe(ORDER_CREATED)(created)
    events.subscribe(ORDER_STATUS_CHANGED)(changed)
    try:
        order = await staff_order(client, staff)
        await _status(client, staff, order["id"], {"status": "rejected", "reason": "No"})
    finally:
        events.unsubscribe(ORDER_CREATED, created)
        events.unsubscribe(ORDER_STATUS_CHANGED, changed)

    assert seen[0][0] == "created"
    assert seen[0][1].actor_type == "staff"
    assert (seen[1][1].old_status, seen[1][1].new_status, seen[1][1].reason) == (
        "pending",
        "rejected",
        "No",
    )
    assert not hasattr(seen[1][1], "internal_notes")


async def test_reference_numbers_never_repeat_under_concurrency() -> None:
    """Two real connections race for the next number (outside the test transaction, on a year no
    other test uses, cleaned up afterwards): the row lock makes them get 1 and 2."""
    from sqlalchemy import delete, pool
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.features.orders import repository
    from app.features.orders.models import OrderReferenceCounter
    from tests.conftest import TEST_DATABASE_URL

    engine = create_async_engine(TEST_DATABASE_URL, poolclass=pool.NullPool)
    year = 1999

    async def issue() -> int:
        async with AsyncSession(engine) as s:
            number = await repository.next_reference_number(s, year)
            await asyncio.sleep(0.05)  # hold the lock while the other one waits
            await s.commit()
            return number

    try:
        numbers = await asyncio.gather(issue(), issue(), issue())
        assert sorted(numbers) == [1, 2, 3]
    finally:
        async with AsyncSession(engine) as s:
            await s.execute(delete(OrderReferenceCounter).where(OrderReferenceCounter.year == year))
            await s.commit()
        await engine.dispose()
