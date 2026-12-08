from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_opaque_token
from app.core.time import utcnow
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
)
from app.features.clients.models import Client, ClientActionToken
from app.features.clients.service import FORGOT_MESSAGE, SIGNUP_MESSAGE
from tests.features.clients.conftest import (
    CLIENT_PASSWORD,
    EventLog,
    MakeClient,
    client_headers,
    login_client,
)

BASE = "/api/v1/client/auth"


def _signup_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": "individual",
        "full_name": "  Jean Habimana ",
        "phone": "0788 123 456",
        "email": "Jean@Example.RW",
        "password": "a-strong-password",
    }
    body.update(overrides)
    return body


async def _client_by_email(session: AsyncSession, email: str) -> Client | None:
    return (await session.execute(select(Client).where(Client.email == email))).scalar_one_or_none()


# --- signup ------------------------------------------------------------------------------


async def test_signup_individual_creates_unverified_client_and_sends_verification(
    client: AsyncClient, session: AsyncSession, published: EventLog
) -> None:
    response = await client.post(f"{BASE}/signup", json=_signup_body())

    assert response.status_code == 202
    assert response.json() == {"message": SIGNUP_MESSAGE}
    created = await _client_by_email(session, "jean@example.rw")
    assert created is not None
    assert created.full_name == "Jean Habimana"
    assert created.phone == "+250788123456"
    assert created.company_name is None
    assert created.email_verified_at is None
    assert created.is_active is True
    event = published.last(VERIFICATION_REQUESTED)
    assert event.email == "jean@example.rw"
    assert event.reason == "signup"
    assert event.code is not None
    assert len(event.code) == 6
    assert event.token is None


async def test_signup_business_requires_company_name(
    client: AsyncClient, session: AsyncSession
) -> None:
    ok = await client.post(
        f"{BASE}/signup",
        json=_signup_body(type="business", company_name="Fresh Foods Ltd", email="b@kulmax.rw"),
    )
    assert ok.status_code == 202
    created = await _client_by_email(session, "b@kulmax.rw")
    assert created is not None
    assert created.company_name == "Fresh Foods Ltd"

    missing = await client.post(
        f"{BASE}/signup", json=_signup_body(type="business", email="c@kulmax.rw")
    )
    assert missing.status_code == 422


async def test_signup_business_stores_category_tin_and_transport(
    client: AsyncClient, session: AsyncSession
) -> None:
    response = await client.post(
        f"{BASE}/signup",
        json=_signup_body(
            type="business",
            company_name="Fresh Foods Ltd",
            email="biz@kulmax.rw",
            business_category="food_beverage",
            tin_number="102 345 678",
            transport_needed="refrigerated",
        ),
    )

    assert response.status_code == 202
    created = await _client_by_email(session, "biz@kulmax.rw")
    assert created is not None
    assert created.business_category == "food_beverage"
    assert created.tin_number == "102345678"
    assert created.transport_needed == "refrigerated"


async def test_signup_individual_may_give_transport_needed(
    client: AsyncClient, session: AsyncSession
) -> None:
    response = await client.post(
        f"{BASE}/signup", json=_signup_body(transport_needed="parcel_delivery")
    )

    assert response.status_code == 202
    created = await _client_by_email(session, "jean@example.rw")
    assert created is not None
    assert created.transport_needed == "parcel_delivery"


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "individual", "company_name": "Should Not Be Here"},
        {"type": "individual", "business_category": "retail"},
        {"type": "individual", "tin_number": "102345678"},
        {"type": "business", "company_name": "X", "tin_number": "12345"},
        {"type": "business", "company_name": "X", "business_category": "mining"},
        {"transport_needed": "rocket"},
        {"phone": "12345"},
        {"email": "not-an-email"},
        {"password": "short"},
        {"full_name": "   "},
        {"type": "government"},
        {"is_active": False},  # unknown fields are rejected
    ],
)
async def test_signup_validates_input(client: AsyncClient, overrides: dict[str, Any]) -> None:
    response = await client.post(f"{BASE}/signup", json=_signup_body(**overrides))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_signup_with_existing_email_looks_identical_and_notifies_owner(
    client: AsyncClient,
    session: AsyncSession,
    make_client: MakeClient,
    published: EventLog,
) -> None:
    owner = await make_client(email="taken@kulmax.rw")

    response = await client.post(f"{BASE}/signup", json=_signup_body(email="TAKEN@kulmax.rw"))

    assert response.status_code == 202
    assert response.json() == {"message": SIGNUP_MESSAGE}
    count = await session.scalar(select(func.count()).where(Client.email == "taken@kulmax.rw"))
    assert count == 1
    assert published.last(SIGNUP_EXISTING_EMAIL).client_id == owner.id
    assert published.of(VERIFICATION_REQUESTED) == []


async def test_signup_is_rate_limited_per_ip(client: AsyncClient) -> None:
    for i in range(5):
        ok = await client.post(f"{BASE}/signup", json=_signup_body(email=f"s{i}@kulmax.rw"))
        assert ok.status_code == 202
    response = await client.post(f"{BASE}/signup", json=_signup_body(email="s9@kulmax.rw"))
    assert response.status_code == 429
    assert "retry-after" in response.headers


# --- verification ------------------------------------------------------------------------


async def _signup_and_login(client: AsyncClient, published: EventLog) -> tuple[dict[str, str], str]:
    """Sign up, then sign in as the new (unverified) client. Returns headers and the code."""
    await client.post(f"{BASE}/signup", json=_signup_body())
    code = published.last(VERIFICATION_REQUESTED).code
    tokens = await login_client(client, "jean@example.rw", "a-strong-password")
    return {"Authorization": f"Bearer {tokens['access_token']}"}, code


async def test_verify_email_with_the_code(client: AsyncClient, published: EventLog) -> None:
    headers, code = await _signup_and_login(client, published)

    response = await client.post(f"{BASE}/verify-email-code", json={"code": code}, headers=headers)

    assert response.status_code == 200
    assert response.json()["email_verified"] is True
    again = await client.post(f"{BASE}/verify-email-code", json={"code": code}, headers=headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_verified"


async def test_wrong_code_is_refused_then_limited(client: AsyncClient, published: EventLog) -> None:
    headers, code = await _signup_and_login(client, published)
    wrong = "000000" if code != "000000" else "111111"

    for _ in range(5):
        response = await client.post(
            f"{BASE}/verify-email-code", json={"code": wrong}, headers=headers
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_code"

    limited = await client.post(f"{BASE}/verify-email-code", json={"code": code}, headers=headers)
    assert limited.status_code == 429


@pytest.mark.parametrize("bad", ["12345", "1234567", "abcdef", ""])
async def test_code_must_be_six_digits(client: AsyncClient, published: EventLog, bad: str) -> None:
    headers, _ = await _signup_and_login(client, published)
    response = await client.post(f"{BASE}/verify-email-code", json={"code": bad}, headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_expired_code_is_refused(
    client: AsyncClient, session: AsyncSession, published: EventLog
) -> None:
    headers, code = await _signup_and_login(client, published)
    stored = (await session.execute(select(ClientActionToken))).scalar_one()
    stored.expires_at = utcnow() - timedelta(seconds=1)
    await session.commit()

    response = await client.post(f"{BASE}/verify-email-code", json={"code": code}, headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "code_expired"


async def test_code_is_not_stored_in_clear(
    client: AsyncClient, session: AsyncSession, published: EventLog
) -> None:
    _, code = await _signup_and_login(client, published)
    stored = (await session.execute(select(ClientActionToken))).scalar_one()
    assert code not in stored.token_hash
    assert stored.token_hash != hash_opaque_token(code)


async def test_code_needs_a_signed_in_client(client: AsyncClient) -> None:
    response = await client.post(f"{BASE}/verify-email-code", json={"code": "123456"})
    assert response.status_code == 401


async def test_resend_verification_replaces_the_old_code(
    client: AsyncClient, make_client: MakeClient, published: EventLog
) -> None:
    unverified = await make_client(verified=False)
    headers = client_headers(unverified)

    first = await client.post(f"{BASE}/resend-verification", headers=headers)
    second = await client.post(f"{BASE}/resend-verification", headers=headers)
    assert first.status_code == second.status_code == 202
    old_code, new_code = [e.code for e in published.of(VERIFICATION_REQUESTED)]

    if old_code != new_code:  # 1 in a million they are the same
        old = await client.post(
            f"{BASE}/verify-email-code", json={"code": old_code}, headers=headers
        )
        assert old.status_code == 422
    new = await client.post(f"{BASE}/verify-email-code", json={"code": new_code}, headers=headers)
    assert new.status_code == 200


async def test_resend_verification_when_already_verified(
    client: AsyncClient, make_client: MakeClient
) -> None:
    verified = await make_client(verified=True)
    response = await client.post(f"{BASE}/resend-verification", headers=client_headers(verified))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_verified"


# --- login -------------------------------------------------------------------------------


async def test_login_works_before_verification(
    client: AsyncClient, session: AsyncSession, make_client: MakeClient
) -> None:
    unverified = await make_client(verified=False)

    tokens = await login_client(client, unverified.email.upper())

    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 15 * 60
    me = await client.get(
        "/api/v1/client/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["email_verified"] is False
    await session.refresh(unverified)
    assert unverified.last_login_at is not None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/v1/client/orders"),
        ("post", "/api/v1/client/orders"),
        ("patch", "/api/v1/client/me"),
    ],
)
async def test_unverified_client_only_reaches_profile_and_verification(
    client: AsyncClient, make_client: MakeClient, method: str, path: str
) -> None:
    unverified = await make_client(verified=False)
    headers = client_headers(unverified)

    response = await client.request(method, path, json={}, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "email_not_verified"
    assert (await client.get("/api/v1/client/me", headers=headers)).status_code == 200


@pytest.mark.parametrize("case", ["wrong_password", "unknown_email"])
async def test_login_failures_look_the_same(
    client: AsyncClient, make_client: MakeClient, case: str
) -> None:
    existing = await make_client()
    email, password = {
        "wrong_password": (existing.email, "wrong-password"),
        "unknown_email": ("nobody@kulmax.rw", CLIENT_PASSWORD),
    }[case]

    response = await client.post(f"{BASE}/login", json={"email": email, "password": password})

    assert response.status_code == 401
    assert response.json()["error"] == {
        "code": "invalid_credentials",
        "message": "Invalid email or password",
        "details": {},
    }


async def test_deactivated_client_cannot_log_in(
    client: AsyncClient, make_client: MakeClient
) -> None:
    inactive = await make_client(active=False)
    response = await client.post(
        f"{BASE}/login", json={"email": inactive.email, "password": CLIENT_PASSWORD}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_deactivated"


async def test_login_is_rate_limited(client: AsyncClient, make_client: MakeClient) -> None:
    existing = await make_client()
    body = {"email": existing.email, "password": "wrong-password"}
    for _ in range(10):
        assert (await client.post(f"{BASE}/login", json=body)).status_code == 401
    response = await client.post(f"{BASE}/login", json=body)
    assert response.status_code == 429


# --- refresh / logout --------------------------------------------------------------------


async def test_refresh_rotates_the_token(client: AsyncClient, make_client: MakeClient) -> None:
    existing = await make_client()
    first = await login_client(client, existing.email)

    rotated = await client.post(f"{BASE}/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]

    me = await client.get(
        "/api/v1/client/me", headers={"Authorization": f"Bearer {second['access_token']}"}
    )
    assert me.status_code == 200


async def test_reusing_a_rotated_refresh_token_revokes_the_whole_session(
    client: AsyncClient, make_client: MakeClient
) -> None:
    existing = await make_client()
    first = await login_client(client, existing.email)
    second = (
        await client.post(f"{BASE}/refresh", json={"refresh_token": first["refresh_token"]})
    ).json()

    stolen = await client.post(f"{BASE}/refresh", json={"refresh_token": first["refresh_token"]})
    assert stolen.status_code == 401

    # The legitimate latest token is now dead too.
    latest = await client.post(f"{BASE}/refresh", json={"refresh_token": second["refresh_token"]})
    assert latest.status_code == 401


async def test_refresh_fails_for_deactivated_client(
    client: AsyncClient, session: AsyncSession, make_client: MakeClient
) -> None:
    existing = await make_client()
    tokens = await login_client(client, existing.email)
    existing.is_active = False
    await session.commit()

    response = await client.post(f"{BASE}/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401


async def test_logout_revokes_the_refresh_token(
    client: AsyncClient, make_client: MakeClient
) -> None:
    existing = await make_client()
    tokens = await login_client(client, existing.email)

    response = await client.post(f"{BASE}/logout", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 204

    after = await client.post(f"{BASE}/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert after.status_code == 401
    unknown = await client.post(f"{BASE}/logout", json={"refresh_token": "unknown"})
    assert unknown.status_code == 204


# --- forgot / reset password -------------------------------------------------------------


async def test_forgot_password_always_answers_the_same(
    client: AsyncClient, make_client: MakeClient, published: EventLog
) -> None:
    active = await make_client()
    inactive = await make_client(active=False)

    responses = [
        await client.post(f"{BASE}/forgot-password", json={"email": email})
        for email in (active.email, "nobody@kulmax.rw", inactive.email)
    ]

    assert {r.status_code for r in responses} == {202}
    assert {r.json()["message"] for r in responses} == {FORGOT_MESSAGE}
    sent = published.of(PASSWORD_RESET_REQUESTED)
    assert [e.client_id for e in sent] == [active.id]


async def test_reset_password_flow(
    client: AsyncClient, make_client: MakeClient, published: EventLog
) -> None:
    existing = await make_client(verified=False)
    old_session = await login_client(client, existing.email)
    await client.post(f"{BASE}/forgot-password", json={"email": existing.email})
    token = published.last(PASSWORD_RESET_REQUESTED).token

    response = await client.post(
        f"{BASE}/reset-password", json={"token": token, "new_password": "brand-new-password"}
    )
    assert response.status_code == 200

    old_login = await client.post(
        f"{BASE}/login", json={"email": existing.email, "password": CLIENT_PASSWORD}
    )
    assert old_login.status_code == 401
    new_tokens = await login_client(client, existing.email, "brand-new-password")
    me = await client.get(
        "/api/v1/client/me", headers={"Authorization": f"Bearer {new_tokens['access_token']}"}
    )
    assert me.json()["email_verified"] is True  # the link proved ownership

    # Existing sessions are ended, and the link works only once.
    refresh = await client.post(
        f"{BASE}/refresh", json={"refresh_token": old_session["refresh_token"]}
    )
    assert refresh.status_code == 401
    reused = await client.post(
        f"{BASE}/reset-password", json={"token": token, "new_password": "another-password"}
    )
    assert reused.status_code == 400


async def test_forgot_password_is_rate_limited_per_email(
    client: AsyncClient, make_client: MakeClient
) -> None:
    existing = await make_client()
    for _ in range(3):
        ok = await client.post(f"{BASE}/forgot-password", json={"email": existing.email})
        assert ok.status_code == 202
    response = await client.post(f"{BASE}/forgot-password", json={"email": existing.email})
    assert response.status_code == 429
