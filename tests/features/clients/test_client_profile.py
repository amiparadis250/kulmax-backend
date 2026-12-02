from httpx import AsyncClient

from app.features.clients.events import VERIFICATION_REQUESTED
from app.features.clients.models import ClientType
from app.features.users.models import User
from tests.conftest import auth_headers
from tests.features.clients.conftest import (
    CLIENT_PASSWORD,
    EventLog,
    MakeClient,
    client_headers,
    login_client,
)

ME = "/api/v1/client/me"


async def test_me_returns_only_the_callers_profile(
    client: AsyncClient, make_client: MakeClient
) -> None:
    alice = await make_client(full_name="Alice")
    bob = await make_client(full_name="Bob")

    alice_me = (await client.get(ME, headers=client_headers(alice))).json()
    bob_me = (await client.get(ME, headers=client_headers(bob))).json()

    assert alice_me["id"] == str(alice.id)
    assert bob_me["id"] == str(bob.id)
    assert "password_hash" not in alice_me
    assert "is_active" not in alice_me


async def test_me_requires_a_client_token(client: AsyncClient, staff: User) -> None:
    assert (await client.get(ME)).status_code == 401
    # A staff token never works on client routes.
    response = await client.get(ME, headers=auth_headers(staff))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


async def test_deactivated_client_token_stops_working(
    client: AsyncClient, make_client: MakeClient
) -> None:
    inactive = await make_client(active=False)
    assert (await client.get(ME, headers=client_headers(inactive))).status_code == 401


async def test_update_profile_fields(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client()

    response = await client.patch(
        ME,
        json={"full_name": "Alice U.", "phone": "+250 722 000 111", "address": "Kigali, KN 5"},
        headers=client_headers(me),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["full_name"] == "Alice U."
    assert body["phone"] == "+250722000111"
    assert body["address"] == "Kigali, KN 5"


async def test_switching_to_business_requires_company_name(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    headers = client_headers(me)

    missing = await client.patch(ME, json={"type": "business"}, headers=headers)
    assert missing.status_code == 422

    ok = await client.patch(
        ME, json={"type": "business", "company_name": "Alice Farms"}, headers=headers
    )
    assert ok.status_code == 200
    assert ok.json()["company_name"] == "Alice Farms"

    back = await client.patch(ME, json={"type": "individual"}, headers=headers)
    assert back.json()["company_name"] is None


async def test_business_fields_update_and_clear_when_switching_to_individual(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client(client_type=ClientType.BUSINESS, company_name="Fresh Foods")
    headers = client_headers(me)

    ok = await client.patch(
        ME,
        json={
            "business_category": "retail",
            "tin_number": "102345678",
            "transport_needed": "other",
        },
        headers=headers,
    )
    assert ok.status_code == 200
    assert ok.json()["business_category"] == "retail"
    assert ok.json()["tin_number"] == "102345678"

    back = await client.patch(ME, json={"type": "individual"}, headers=headers)
    assert back.status_code == 200
    body = back.json()
    assert body["company_name"] is None
    assert body["business_category"] is None
    assert body["tin_number"] is None
    assert body["transport_needed"] == "other"


async def test_individual_cannot_set_business_fields(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    response = await client.patch(ME, json={"tin_number": "102345678"}, headers=client_headers(me))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "business_only_field"


async def test_business_cannot_clear_company_name(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client(client_type=ClientType.BUSINESS, company_name="Fresh Foods")
    response = await client.patch(ME, json={"company_name": None}, headers=client_headers(me))
    assert response.status_code == 422


async def test_profile_rejects_unknown_fields(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client(verified=False)
    response = await client.patch(
        ME, json={"email_verified_at": "2026-01-01T00:00:00Z"}, headers=client_headers(me)
    )
    assert response.status_code == 422


async def test_change_password_needs_current_password(
    client: AsyncClient, make_client: MakeClient
) -> None:
    me = await make_client()
    headers = client_headers(me)

    no_current = await client.patch(ME, json={"new_password": "new-password-1"}, headers=headers)
    assert no_current.status_code == 422

    wrong = await client.patch(
        ME,
        json={"new_password": "new-password-1", "current_password": "wrong"},
        headers=headers,
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "wrong_password"

    ok = await client.patch(
        ME,
        json={"new_password": "new-password-1", "current_password": CLIENT_PASSWORD},
        headers=headers,
    )
    assert ok.status_code == 200
    await login_client(client, me.email, "new-password-1")


async def test_change_email_takes_effect_only_after_verification(
    client: AsyncClient, make_client: MakeClient, published: EventLog
) -> None:
    me = await make_client(email="old@kulmax.rw")
    headers = client_headers(me)

    response = await client.post(
        f"{ME}/change-email",
        json={"new_email": "New@Kulmax.rw", "current_password": CLIENT_PASSWORD},
        headers=headers,
    )
    assert response.status_code == 202
    event = published.last(VERIFICATION_REQUESTED)
    assert event.email == "new@kulmax.rw"
    assert event.reason == "email_change"

    # Old email still logs in until the link is used.
    await login_client(client, "old@kulmax.rw")
    assert (await client.get(ME, headers=headers)).json()["email"] == "old@kulmax.rw"

    verified = await client.post("/api/v1/client/auth/verify-email", json={"token": event.token})
    assert verified.status_code == 200
    assert verified.json()["email"] == "new@kulmax.rw"
    assert verified.json()["email_verified"] is True
    await login_client(client, "new@kulmax.rw")


async def test_change_email_errors(client: AsyncClient, make_client: MakeClient) -> None:
    me = await make_client()
    other = await make_client(email="other@kulmax.rw")
    headers = client_headers(me)
    url = f"{ME}/change-email"

    wrong = await client.post(
        url, json={"new_email": "x@kulmax.rw", "current_password": "wrong"}, headers=headers
    )
    assert wrong.status_code == 400

    taken = await client.post(
        url, json={"new_email": other.email, "current_password": CLIENT_PASSWORD}, headers=headers
    )
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "email_taken"
