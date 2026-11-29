"""Staff and client tokens are separate worlds (ADR 0006)."""

import uuid

import jwt
import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.core.errors import AuthenticationError
from app.core.security import create_token, decode_token
from app.features.users.models import User


def test_tokens_carry_their_audience() -> None:
    subject = uuid.uuid4()
    staff_token, _ = create_token(subject, "access", audience="staff")
    client_token, _ = create_token(subject, "access", audience="client")

    assert decode_token(staff_token, "access", audience="staff").audience == "staff"
    assert decode_token(client_token, "access", audience="client").subject_id == subject


@pytest.mark.parametrize(("issued", "expected"), [("staff", "client"), ("client", "staff")])
def test_token_for_one_audience_is_rejected_by_the_other(issued: str, expected: str) -> None:
    token, _ = create_token(uuid.uuid4(), "access", audience=issued)  # type: ignore[arg-type]
    with pytest.raises(AuthenticationError) as exc_info:
        decode_token(token, "access", audience=expected)  # type: ignore[arg-type]
    assert exc_info.value.code == "invalid_token"


def test_client_access_token_lasts_15_minutes() -> None:
    _, lifetime = create_token(uuid.uuid4(), "access", audience="client")
    assert lifetime == get_settings().client_access_token_minutes * 60 == 15 * 60


def test_client_refresh_tokens_are_not_jwts() -> None:
    with pytest.raises(ValueError, match="opaque"):
        create_token(uuid.uuid4(), "refresh", audience="client")


async def test_client_token_is_refused_on_staff_routes(client: AsyncClient, staff: User) -> None:
    # Same subject id as a real staff user: only the audience differs.
    token, _ = create_token(staff.id, "access", audience="client")
    for path in ("/api/v1/ops/auth/me", "/api/v1/ops/users"):
        response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_token"


async def test_token_without_audience_is_refused(client: AsyncClient, staff: User) -> None:
    settings = get_settings()
    legacy = jwt.encode(
        {"sub": str(staff.id), "type": "access", "exp": 9_999_999_999},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    response = await client.get(
        "/api/v1/ops/auth/me", headers={"Authorization": f"Bearer {legacy}"}
    )
    assert response.status_code == 401


async def test_old_unprefixed_staff_routes_are_gone(client: AsyncClient) -> None:
    for path in ("/api/v1/auth/me", "/api/v1/users"):
        assert (await client.get(path)).status_code == 404
