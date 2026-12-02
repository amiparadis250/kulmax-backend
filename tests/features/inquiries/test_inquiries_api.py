from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.roles import Role
from app.features.inquiries.events import INQUIRY_RECEIVED
from app.features.inquiries.models import Inquiry
from app.features.inquiries.service import RECEIVED_MESSAGE
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers

PUBLIC = "/api/v1/client/inquiries"
OPS = "/api/v1/ops/inquiries"


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "  Aline Uwase ",
        "email": "Aline@Farm.RW",
        "company": "Green Farm",
        "phone": "",
        "service": "General inquiry",
        "commodity": "Fresh milk",
        "origin": "Musanze",
        "destination": "Kigali",
        "temperature_range": "Chilled (+2°C to +8°C)",
        "volume": "",
        "timeline": "Weekly",
        "message": "Can you collect twice a week?",
    }
    body.update(overrides)
    return body


@pytest.fixture
def received() -> Iterator[list[Any]]:
    log: list[Any] = []

    async def handler(payload: Any) -> None:
        log.append(payload)

    events.subscribe(INQUIRY_RECEIVED)(handler)
    yield log
    events.unsubscribe(INQUIRY_RECEIVED, handler)


async def _submit(client: AsyncClient, **overrides: Any) -> str:
    response = await client.post(PUBLIC, json=_body(**overrides))
    assert response.status_code == 201, response.text
    return str(response.json()["message"])


# --- public submit ---------------------------------------------------------------------------


async def test_public_submit_stores_a_new_inquiry(
    client: AsyncClient, session: AsyncSession, received: list[Any]
) -> None:
    assert await _submit(client) == RECEIVED_MESSAGE

    stored = (await session.execute(select(Inquiry))).scalar_one()
    assert stored.name == "Aline Uwase"
    assert stored.email == "aline@farm.rw"
    assert stored.phone is None  # empty string → null
    assert stored.volume is None
    assert stored.status == "new"
    assert len(received) == 1
    assert received[0].inquiry_id == stored.id


@pytest.mark.parametrize(
    "overrides",
    [{"name": "  "}, {"email": "nope"}, {"is_admin": True}, {"message": "x" * 5001}],
)
async def test_public_submit_validates(client: AsyncClient, overrides: dict[str, Any]) -> None:
    response = await client.post(PUBLIC, json=_body(**overrides))
    assert response.status_code == 422


async def test_public_submit_is_rate_limited_per_ip(client: AsyncClient) -> None:
    for _ in range(5):
        await _submit(client)

    response = await client.post(PUBLIC, json=_body())

    assert response.status_code == 429
    assert "Retry-After" in response.headers


# --- admin -----------------------------------------------------------------------------------


async def test_admin_lists_newest_first_filters_and_searches(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    await _submit(client, name="First", commodity="Bananas")
    await _submit(client, name="Second", commodity="Frozen fish")
    # One test transaction gives both rows the same now(); make "First" clearly older.
    first = (await session.execute(select(Inquiry).where(Inquiry.name == "First"))).scalar_one()
    first.created_at = first.created_at - timedelta(minutes=5)
    await session.commit()
    headers = auth_headers(admin)

    listed = (await client.get(OPS, headers=headers)).json()
    assert listed["total"] == 2
    assert [i["name"] for i in listed["items"]] == ["Second", "First"]

    found = (await client.get(OPS, params={"q": "fish"}, headers=headers)).json()
    assert [i["name"] for i in found["items"]] == ["Second"]

    handled = (await client.get(OPS, params={"status": "handled"}, headers=headers)).json()
    assert handled["total"] == 0


@pytest.mark.parametrize("role", [Role.STAFF, Role.ACCOUNTANT])
async def test_only_admin_reads_and_handles(
    client: AsyncClient, make_user: MakeUser, role: Role
) -> None:
    await _submit(client)
    other = auth_headers(await make_user(role))

    assert (await client.get(OPS, headers=other)).status_code == 403


async def test_handle_and_reopen(client: AsyncClient, admin: User, session: AsyncSession) -> None:
    await _submit(client)
    inquiry_id = (await session.execute(select(Inquiry.id))).scalar_one()
    headers = auth_headers(admin)

    handled = await client.post(f"{OPS}/{inquiry_id}/handle", headers=headers)
    assert handled.status_code == 200
    body = handled.json()
    assert body["status"] == "handled"
    assert body["handled_by"] == str(admin.id)
    assert body["handled_by_name"] == admin.full_name
    assert body["handled_at"]

    twice = await client.post(f"{OPS}/{inquiry_id}/handle", headers=headers)
    assert twice.status_code == 409
    assert twice.json()["error"]["code"] == "already_handled"

    reopened = (await client.post(f"{OPS}/{inquiry_id}/reopen", headers=headers)).json()
    assert reopened["status"] == "new"
    assert reopened["handled_by"] is None
    assert reopened["handled_at"] is None

    again = await client.post(f"{OPS}/{inquiry_id}/reopen", headers=headers)
    assert again.json()["error"]["code"] == "already_new"


async def test_handle_unknown_inquiry_is_404(client: AsyncClient, admin: User) -> None:
    response = await client.post(
        f"{OPS}/00000000-0000-0000-0000-000000000000/handle", headers=auth_headers(admin)
    )
    assert response.status_code == 404


async def test_handle_needs_admin(client: AsyncClient, make_user: MakeUser) -> None:
    await _submit(client)
    staff_headers = auth_headers(await make_user(Role.STAFF))
    response = await client.post(
        f"{OPS}/00000000-0000-0000-0000-000000000000/handle", headers=staff_headers
    )
    assert response.status_code == 403
