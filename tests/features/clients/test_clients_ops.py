import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import RateLimitEvent
from app.core.roles import Role
from app.core.time import utcnow
from app.features.clients import service
from app.features.clients.models import ActionPurpose, ClientActionToken, ClientType
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.features.clients.conftest import (
    CLIENT_PASSWORD,
    MakeClient,
    client_headers,
    login_client,
)

OPS = "/api/v1/ops/clients"


@pytest.mark.parametrize("role", list(Role))
async def test_every_staff_role_can_list_and_view_clients(
    client: AsyncClient, make_user: MakeUser, make_client: MakeClient, role: Role
) -> None:
    headers = auth_headers(await make_user(role))
    alice = await make_client(full_name="Alice")

    listing = await client.get(OPS, headers=headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1

    one = await client.get(f"{OPS}/{alice.id}", headers=headers)
    assert one.status_code == 200
    assert one.json()["is_active"] is True
    assert "password_hash" not in one.json()


async def test_list_filters_and_search(
    client: AsyncClient, staff: User, make_client: MakeClient
) -> None:
    await make_client(full_name="Alice", verified=True)
    await make_client(
        full_name="Bob", client_type=ClientType.BUSINESS, company_name="Fresh Foods Ltd"
    )
    await make_client(full_name="Carol", active=False, verified=False)
    headers = auth_headers(staff)

    async def names(query: str) -> set[str]:
        body = (await client.get(f"{OPS}?{query}", headers=headers)).json()
        return {c["full_name"] for c in body["items"]}

    assert await names("type=business") == {"Bob"}
    assert await names("is_active=false") == {"Carol"}
    assert await names("email_verified=false") == {"Carol"}
    assert await names("q=fresh") == {"Bob"}


async def test_unknown_client_returns_404(client: AsyncClient, staff: User) -> None:
    response = await client.get(f"{OPS}/{uuid.uuid4()}", headers=auth_headers(staff))
    assert response.status_code == 404


@pytest.mark.parametrize("role", [Role.ADMIN])
async def test_admin_deactivates_and_reactivates(
    client: AsyncClient, make_user: MakeUser, make_client: MakeClient, role: Role
) -> None:
    headers = auth_headers(await make_user(role))
    target = await make_client()
    tokens = await login_client(client, target.email)

    off = await client.post(f"{OPS}/{target.id}/deactivate", headers=headers)
    assert off.status_code == 200
    assert off.json()["is_active"] is False

    # Deactivated: cannot log in, refresh or use the access token.
    login = await client.post(
        "/api/v1/client/auth/login", json={"email": target.email, "password": CLIENT_PASSWORD}
    )
    assert login.status_code == 403
    refresh = await client.post(
        "/api/v1/client/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code == 401
    assert (
        await client.get("/api/v1/client/me", headers=client_headers(target))
    ).status_code == 401

    again = await client.post(f"{OPS}/{target.id}/deactivate", headers=headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_inactive"

    on = await client.post(f"{OPS}/{target.id}/reactivate", headers=headers)
    assert on.status_code == 200
    await login_client(client, target.email)


@pytest.mark.parametrize("role", [Role.STAFF, Role.ACCOUNTANT])
async def test_staff_and_accountant_cannot_deactivate_or_reactivate(
    client: AsyncClient, make_user: MakeUser, make_client: MakeClient, role: Role
) -> None:
    headers = auth_headers(await make_user(role))
    target = await make_client()
    for action in ("deactivate", "reactivate"):
        response = await client.post(f"{OPS}/{target.id}/{action}", headers=headers)
        assert response.status_code == 403


async def test_client_token_is_refused_on_ops_client_routes(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    headers = client_headers(me)
    for method, path in [
        ("GET", OPS),
        ("GET", f"{OPS}/{me.id}"),
        ("POST", f"{OPS}/{me.id}/deactivate"),
    ]:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 401


async def test_cleanup_removes_stale_tokens_and_rate_limit_rows(
    session: AsyncSession, make_client: MakeClient
) -> None:
    owner = await make_client()
    session.add(
        ClientActionToken(
            client_id=owner.id,
            purpose=ActionPurpose.VERIFY_EMAIL,
            token_hash="a" * 64,
            expires_at=utcnow() - timedelta(minutes=1),
        )
    )
    session.add(
        ClientActionToken(
            client_id=owner.id,
            purpose=ActionPurpose.VERIFY_EMAIL,
            token_hash="b" * 64,
            expires_at=utcnow() + timedelta(hours=1),
        )
    )
    session.add(RateLimitEvent(key="old", created_at=utcnow() - timedelta(days=2)))
    await session.commit()

    await service.cleanup_stale_tokens(session)

    remaining = (await session.scalars(select(ClientActionToken.token_hash))).all()
    assert remaining == ["b" * 64]
    assert await session.scalar(select(func.count()).select_from(RateLimitEvent)) == 0


async def test_list_and_detail_include_orders_and_money(
    client: AsyncClient, staff: User, make_client: MakeClient
) -> None:
    from tests.features.orders.conftest import OPS_ORDERS, confirm_body, order_body

    buyer = await make_client()
    headers = auth_headers(staff)
    first = (
        await client.post(OPS_ORDERS, json=order_body(client_id=str(buyer.id)), headers=headers)
    ).json()
    await client.post(OPS_ORDERS, json=order_body(client_id=str(buyer.id)), headers=headers)
    await client.post(
        f"{OPS_ORDERS}/{first['id']}/status",
        json=confirm_body(agreed_price_rwf=300000),
        headers=headers,
    )

    row = (await client.get(OPS, params={"q": buyer.email}, headers=headers)).json()["items"][0]
    assert row["orders_count"] == 2
    assert row["owed_rwf"] == 0  # nothing delivered yet

    detail = (await client.get(f"{OPS}/{buyer.id}", headers=headers)).json()
    assert detail["order_counts"]["pending"] == 1
    assert detail["order_counts"]["confirmed"] == 1
    assert detail["order_counts"]["delivered"] == 0
    assert len(detail["recent_orders"]) == 2
    assert detail["recent_orders"][0]["reference"].startswith("ORD-")
    assert detail["totals"] == {
        "ordered_rwf": 300000,
        "paid_rwf": 0,
        "owed_rwf": 0,
        "open_rwf": 300000,
    }
