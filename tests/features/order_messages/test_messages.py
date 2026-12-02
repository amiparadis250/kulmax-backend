from typing import Any

import pytest
from httpx import AsyncClient

from app.core.roles import Role
from app.features.clients.models import Client
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.clients.conftest import (
    MakeClient,
    client_headers,
)
from tests.features.orders.conftest import CLIENT_ORDERS, OPS_ORDERS, order_body, staff_order

FEED = "/api/v1/ops/notifications/feed"


async def _client_order(http: AsyncClient, me: Client) -> dict[str, Any]:
    response = await http.post(CLIENT_ORDERS, json=order_body(), headers=client_headers(me))
    assert response.status_code == 201
    data: dict[str, Any] = response.json()
    return data


def _client_thread(order_id: str) -> str:
    return f"{CLIENT_ORDERS}/{order_id}/messages"


def _ops_thread(order_id: str) -> str:
    return f"{OPS_ORDERS}/{order_id}/messages"


async def test_client_and_staff_exchange_messages_with_unread_counts(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client(full_name="Aline Uwase")
    ch, sh = client_headers(me), auth_headers(staff)
    order = await _client_order(client, me)

    posted = await client.post(
        _client_thread(order["id"]), json={"body": "  Can you come at 7?  "}, headers=ch
    )
    assert posted.status_code == 201
    assert posted.json()["body"] == "Can you come at 7?"
    assert posted.json()["sender_name"] == "Aline Uwase"

    staff_list = (await client.get(OPS_ORDERS, headers=sh)).json()["items"]
    assert staff_list[0]["unread_messages"] == 1
    unread_only = (await client.get(OPS_ORDERS, params={"has_unread": True}, headers=sh)).json()
    assert unread_only["total"] == 1

    thread = (await client.get(_ops_thread(order["id"]), headers=sh)).json()["items"]
    assert thread[0]["sender_type"] == "client"
    assert thread[0]["read_by_staff_at"] is None

    assert (await client.post(f"{_ops_thread(order['id'])}/read", headers=sh)).status_code == 204
    assert (await client.get(OPS_ORDERS, headers=sh)).json()["items"][0]["unread_messages"] == 0
    assert (await client.get(OPS_ORDERS, params={"has_unread": True}, headers=sh)).json()[
        "total"
    ] == 0

    reply = await client.post(_ops_thread(order["id"]), json={"body": "Yes, 7am."}, headers=sh)
    assert reply.status_code == 201
    assert reply.json()["sender_name"] == staff.full_name

    mine = (await client.get(CLIENT_ORDERS, headers=ch)).json()["items"][0]
    assert mine["unread_messages"] == 1
    client_thread = (await client.get(_client_thread(order["id"]), headers=ch)).json()["items"]
    assert [m["sender_name"] for m in client_thread] == ["Aline Uwase", "Kulmax"]
    assert client_thread[1]["read"] is False
    assert "sender_staff_id" not in client_thread[1]

    assert (await client.post(f"{_client_thread(order['id'])}/read", headers=ch)).status_code == 204
    assert (await client.get(CLIENT_ORDERS, headers=ch)).json()["items"][0]["unread_messages"] == 0


async def test_other_client_gets_404_on_thread(
    client: AsyncClient, make_client: MakeClient
) -> None:
    alice, bob = await make_client(), await make_client()
    order = await _client_order(client, alice)
    bh = client_headers(bob)
    url = _client_thread(order["id"])
    assert (await client.get(url, headers=bh)).status_code == 404
    assert (await client.post(url, json={"body": "hi"}, headers=bh)).status_code == 404
    assert (await client.post(f"{url}/read", headers=bh)).status_code == 404


@pytest.mark.parametrize("body", ["", "   ", "x" * 2001])
async def test_body_is_validated(client: AsyncClient, make_client: MakeClient, body: str) -> None:
    me = await make_client()
    order = await _client_order(client, me)
    response = await client.post(
        _client_thread(order["id"]), json={"body": body}, headers=client_headers(me)
    )
    assert response.status_code == 422


async def test_no_edit_or_delete(client: AsyncClient, make_client: MakeClient, staff: User) -> None:
    me = await make_client()
    order = await _client_order(client, me)
    msg = (
        await client.post(
            _client_thread(order["id"]), json={"body": "hi"}, headers=client_headers(me)
        )
    ).json()
    for method in ("PATCH", "DELETE", "PUT"):
        r = await client.request(
            method, f"{_ops_thread(order['id'])}/{msg['id']}", headers=auth_headers(staff)
        )
        assert r.status_code in (404, 405)


async def test_accountant_reads_but_cannot_post_or_mark(
    client: AsyncClient, make_client: MakeClient, make_user: MakeUser
) -> None:
    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    order = await _client_order(client, await make_client())
    assert (await client.get(_ops_thread(order["id"]), headers=accountant)).status_code == 200
    assert (
        await client.post(_ops_thread(order["id"]), json={"body": "x"}, headers=accountant)
    ).status_code == 403
    assert (
        await client.post(f"{_ops_thread(order['id'])}/read", headers=accountant)
    ).status_code == 403


async def test_closed_thread_is_read_only(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client()
    ch, sh = client_headers(me), auth_headers(staff)
    order = await _client_order(client, me)
    await client.post(_client_thread(order["id"]), json={"body": "before"}, headers=ch)
    await client.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "rejected", "reason": "No"},
        headers=sh,
    )

    for url, headers in ((_client_thread(order["id"]), ch), (_ops_thread(order["id"]), sh)):
        r = await client.post(url, json={"body": "after"}, headers=headers)
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "thread_closed"
        assert (await client.get(url, headers=headers)).json()["total"] == 1


async def test_staff_cannot_message_walk_in_order(client: AsyncClient, staff: User) -> None:
    order = await staff_order(client, staff)
    r = await client.post(
        _ops_thread(order["id"]), json={"body": "hi"}, headers=auth_headers(staff)
    )
    assert r.json()["error"]["code"] == "no_client_account"


async def test_client_messages_are_rate_limited(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    order = await _client_order(client, me)
    url, ch = _client_thread(order["id"]), client_headers(me)
    for i in range(10):
        assert (await client.post(url, json={"body": f"m{i}"}, headers=ch)).status_code == 201
    r = await client.post(url, json={"body": "one too many"}, headers=ch)
    assert r.status_code == 429


# --- notification bell (Phase 2 slice) -------------------------------------------------------


async def test_bell_gets_client_order_cancel_and_message(
    client: AsyncClient, make_client: MakeClient, staff: User
) -> None:
    me = await make_client(full_name="Aline Uwase")
    ch, sh = client_headers(me), auth_headers(staff)
    order = await _client_order(client, me)
    await client.post(_client_thread(order["id"]), json={"body": "Hello"}, headers=ch)
    await client.post(
        f"{CLIENT_ORDERS}/{order['id']}/cancel", json={"reason": "Too late"}, headers=ch
    )
    await staff_order(client, staff)  # staff's own order: no bell entry

    feed = (await client.get(FEED, headers=sh)).json()
    templates = [e["template"] for e in feed["items"]]
    assert sorted(templates) == ["client_cancelled_order", "client_message", "client_new_order"]
    assert all(e["order_id"] == order["id"] for e in feed["items"])
    assert any("Too late" in e["message"] for e in feed["items"])

    # Reading the thread clears its "new message" entry; one entry can be marked read directly.
    await client.post(f"{_ops_thread(order['id'])}/read", headers=sh)
    unread = (await client.get(FEED, params={"unread": True}, headers=sh)).json()["items"]
    assert "client_message" not in [e["template"] for e in unread]
    marked = await client.post(f"{FEED}/{unread[0]['id']}/read", headers=sh)
    assert marked.status_code == 200
    assert marked.json()["read_at"]
    assert (await client.get(FEED, params={"unread": True}, headers=sh)).json()["total"] == 1


async def test_feed_unknown_entry_is_404(client: AsyncClient, staff: User) -> None:
    r = await client.post(
        f"{FEED}/00000000-0000-0000-0000-000000000000/read", headers=auth_headers(staff)
    )
    assert r.status_code == 404
