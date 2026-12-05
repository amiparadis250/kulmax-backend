"""API keys (api_keys.md)."""

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.features.api_keys.models import ApiKey
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers

URL = "/api/v1/ops/api-keys"


async def test_key_is_shown_once_and_stored_hashed(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    r = await client.post(
        URL, json={"name": "Hardware company", "mode": "test"}, headers=auth_headers(admin)
    )
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    assert key.startswith("kmx_test_")
    assert r.json()["prefix"] == key[:13]

    listed = (await client.get(URL, headers=auth_headers(admin))).json()
    assert [k["name"] for k in listed] == ["Hardware company"]
    assert "key" not in listed[0]
    row = (await session.execute(select(ApiKey))).scalar_one()
    assert key not in (row.key_hash, row.prefix)


async def test_revoke(client: AsyncClient, admin: User) -> None:
    created = await client.post(
        URL, json={"name": "Gateway", "mode": "live"}, headers=auth_headers(admin)
    )
    r = await client.post(f"{URL}/{created.json()['id']}/revoke", headers=auth_headers(admin))
    assert r.status_code == 200
    assert r.json()["revoked_at"] is not None


async def test_only_admin(client: AsyncClient, make_user: MakeUser) -> None:
    for role in (Role.STAFF, Role.ACCOUNTANT):
        h = auth_headers(await make_user(role))
        assert (await client.get(URL, headers=h)).status_code == 403
        assert (
            await client.post(URL, json={"name": "x", "mode": "live"}, headers=h)
        ).status_code == 403


async def test_validation(client: AsyncClient, admin: User) -> None:
    h = auth_headers(admin)
    assert (await client.post(URL, json={"name": "", "mode": "live"}, headers=h)).status_code == 422
    assert (
        await client.post(URL, json={"name": "x", "mode": "prod"}, headers=h)
    ).status_code == 422
