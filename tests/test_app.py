from datetime import UTC, date, datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core import events
from app.core.config import DEFAULT_DATABASE_URL, DEFAULT_JWT_SECRET, Settings, get_settings
from app.core.time import business_day_start_utc
from app.main import create_app


async def test_health_checks_database(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_unknown_route_uses_error_shape(client: AsyncClient) -> None:
    response = await client.get("/api/v1/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_cors_allows_configured_frontend_origin(client: AsyncClient) -> None:
    response = await client.options(
        "/api/v1/ops/auth/login",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"},
    )
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


async def test_openapi_has_feature_tags(client: AsyncClient) -> None:
    schema = (await client.get("/openapi.json")).json()
    tags = {tag for path in schema["paths"].values() for op in path.values() for tag in op["tags"]}
    assert {"ops-auth", "ops-users", "health"} <= tags


async def test_event_bus_delivers_to_subscribers() -> None:
    received: list[str] = []

    @events.subscribe("test.event")
    async def handler(payload: str) -> None:
        received.append(payload)

    try:
        await events.publish("test.event", "hello")
        await events.publish("other.event", "ignored")
    finally:
        # Only this test's handler: features register theirs at import (e.g. notifications).
        events.unsubscribe("test.event", handler)

    assert received == ["hello"]


def test_business_day_starts_at_kigali_midnight() -> None:
    # Kigali is UTC+2 with no DST.
    assert business_day_start_utc(date(2026, 1, 15)) == datetime(2026, 1, 14, 22, 0, tzinfo=UTC)


def _production(**overrides: object) -> Settings:
    valid = {
        "app_env": "production",
        "database_url": "postgresql+asyncpg://kulmax:secret@db:5432/kulmax",
        "jwt_secret": "x" * 40,
        "cors_origins": ["https://kulmax.tech", "https://app.kulmax.tech"],
        "email_backend": "smtp",
        "smtp_username": "noreply@kulmax.tech",
        "smtp_password": "mailbox-password",
    }
    return get_settings().model_copy(update={**valid, **overrides})


def test_production_starts_with_valid_settings() -> None:
    create_app(_production())


def test_production_can_run_without_email() -> None:
    create_app(_production(email_backend="fake"))


def test_production_allows_plain_http_on_localhost_only() -> None:
    create_app(_production(cors_origins=["http://app.localhost:8080", "http://localhost:3000"]))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"database_url": DEFAULT_DATABASE_URL}, "DATABASE_URL"),
        ({"jwt_secret": DEFAULT_JWT_SECRET}, "JWT_SECRET"),
        ({"jwt_secret": "too-short"}, "JWT_SECRET"),
        ({"cors_origins": ["http://kulmax.tech"]}, "CORS_ORIGINS"),
        ({"cors_origins": []}, "CORS_ORIGINS"),
        ({"cors_origins": ["http://localhost.evil.com"]}, "CORS_ORIGINS"),
        ({"smtp_password": ""}, "SMTP_PASSWORD"),
    ],
)
def test_production_refuses_unsafe_settings(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(RuntimeError, match=message):
        create_app(_production(**overrides))


async def _get(app: FastAPI, path: str) -> int:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        return (await http.get(path)).status_code


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_docs_are_off_in_production(path: str) -> None:
    assert await _get(create_app(_production()), path) == 404


async def test_expose_docs_turns_them_on_in_production() -> None:
    assert await _get(create_app(_production(expose_docs=True)), "/openapi.json") == 200
