from typing import Any

import pytest
from httpx import AsyncClient

from app.core.roles import Role
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers

URL = "/api/v1/ops/vehicles"


async def _create(
    http: AsyncClient, admin: User, plate: str = "rae 451 b", type_: str = "cold_chain"
) -> dict[str, Any]:
    r = await http.post(URL, json={"plate": plate, "type": type_}, headers=auth_headers(admin))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


async def test_admin_creates_truck_with_normalised_plate(client: AsyncClient, admin: User) -> None:
    truck = await _create(client, admin)
    assert truck["plate"] == "RAE451B"
    assert truck["in_service"] is True
    assert truck["is_active"] is True

    dup = await client.post(
        URL, json={"plate": "RAE-451B", "type": "other"}, headers=auth_headers(admin)
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "plate_taken"


@pytest.mark.parametrize(
    "body",
    [
        {"plate": "R!", "type": "other"},
        {"plate": "RAE451B", "type": "boat"},
        {"plate": "RAE451B", "type": "other", "min_temp_c": 2},
    ],
)
async def test_create_is_validated(client: AsyncClient, admin: User, body: dict[str, Any]) -> None:
    assert (await client.post(URL, json=body, headers=auth_headers(admin))).status_code == 422


async def test_capacity_is_set_changed_and_cleared(client: AsyncClient, admin: User) -> None:
    headers = auth_headers(admin)
    r = await client.post(
        URL, json={"plate": "RAE451B", "type": "cold_chain", "capacity_kg": 3500}, headers=headers
    )
    assert r.status_code == 201, r.text
    truck = r.json()
    assert truck["capacity_kg"] == 3500
    assert (await _create(client, admin, "RAD100A", "other"))["capacity_kg"] is None

    url = f"{URL}/{truck['id']}"
    assert (await client.patch(url, json={"capacity_kg": 5000}, headers=headers)).json()[
        "capacity_kg"
    ] == 5000
    assert (await client.patch(url, json={"capacity_kg": 0}, headers=headers)).status_code == 422
    cleared = await client.patch(url, json={"capacity_kg": None}, headers=headers)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["capacity_kg"] is None


async def test_every_role_lists_and_filters(
    client: AsyncClient, admin: User, make_user: MakeUser
) -> None:
    await _create(client, admin, "RAE451B", "cold_chain")
    other = await _create(client, admin, "RAD100A", "other")
    await client.patch(
        f"{URL}/{other['id']}", json={"is_active": False}, headers=auth_headers(admin)
    )
    for role in Role:
        headers = auth_headers(await make_user(role))
        assert (await client.get(URL, headers=headers)).json()["total"] == 2
    headers = auth_headers(admin)
    assert (await client.get(URL, params={"is_active": True}, headers=headers)).json()["total"] == 1
    assert (await client.get(URL, params={"type": "other"}, headers=headers)).json()["total"] == 1
    assert (await client.get(URL, params={"q": "rae 451"}, headers=headers)).json()["items"][0][
        "plate"
    ] == "RAE451B"


async def test_only_admin_creates_and_edits(
    client: AsyncClient, admin: User, make_user: MakeUser
) -> None:
    truck = await _create(client, admin)
    for role in (Role.STAFF, Role.ACCOUNTANT):
        headers = auth_headers(await make_user(role))
        assert (
            await client.post(URL, json={"plate": "RAB111C", "type": "other"}, headers=headers)
        ).status_code == 403
        assert (
            await client.patch(f"{URL}/{truck['id']}", json={"type": "other"}, headers=headers)
        ).status_code == 403
    edited = await client.patch(
        f"{URL}/{truck['id']}", json={"plate": "rab 222 c"}, headers=auth_headers(admin)
    )
    assert edited.json()["plate"] == "RAB222C"


async def test_admin_and_dispatcher_park_truck_accountant_cannot(
    client: AsyncClient, admin: User, staff: User, make_user: MakeUser
) -> None:
    truck = await _create(client, admin)
    url = f"{URL}/{truck['id']}/in-service"
    parked = await client.put(url, json={"in_service": False}, headers=auth_headers(staff))
    assert parked.json()["in_service"] is False
    accountant = auth_headers(await make_user(Role.ACCOUNTANT))
    assert (await client.put(url, json={"in_service": True}, headers=accountant)).status_code == 403


async def test_unknown_truck_is_404(client: AsyncClient, admin: User) -> None:
    r = await client.get(f"{URL}/00000000-0000-0000-0000-000000000000", headers=auth_headers(admin))
    assert r.status_code == 404
