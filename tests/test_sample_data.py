"""`tasks.py seed-sample`: the whole seed runs through the services and leaves usable data."""

from collections import Counter

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app import sample_data
from app.core.config import get_settings
from app.features.users import service as users_service
from tests.conftest import auth_headers

PASSWORD = "sample-pass-1"


async def _get(http: AsyncClient, path: str, headers: dict[str, str]) -> dict:
    r = await http.get(path, params={"limit": 100}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def test_seed_creates_sample_data_through_the_services(
    client: AsyncClient, session: AsyncSession
) -> None:
    assert not await sample_data._already_seeded(session)
    await sample_data.seed(session, PASSWORD)
    assert await sample_data._already_seeded(session)

    admin = await users_service.authenticate(session, f"admin@{sample_data.DOMAIN}", PASSWORD)
    assert admin is not None
    headers = auth_headers(admin)

    vehicles = await _get(client, "/api/v1/ops/vehicles", headers)
    plates = {v["plate"] for v in vehicles["items"]}
    assert {"RAS901S", "RAS905S"} <= plates

    orders = (await _get(client, "/api/v1/ops/orders", headers))["items"]
    statuses = Counter(o["status"] for o in orders)
    assert statuses == {
        "pending": 3,
        "confirmed": 3,
        "dispatched": 3,
        "delivered": 4,
        "rejected": 1,
        "cancelled": 1,
    }

    sales = (await _get(client, "/api/v1/ops/sales", headers))["items"]
    assert len(sales) == 6  # 5 order payments + 1 one-off sale

    incidents = (await _get(client, "/api/v1/ops/incidents", headers))["items"]
    # The breach truck's cooling fails: too warm, and cooling off.
    assert sorted(i["type"] for i in incidents) == ["cooling_off", "high"]

    inquiries = (await _get(client, "/api/v1/ops/inquiries", headers))["items"]
    assert len(inquiries) == 2

    # Clients can sign in on the portal with the same password.
    r = await client.post(
        "/api/v1/client/auth/login",
        json={"email": f"freshfoods@{sample_data.DOMAIN}", "password": PASSWORD},
    )
    assert r.status_code == 200, r.text


def test_refused_in_production_without_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    production = get_settings().model_copy(update={"app_env": "production"})
    monkeypatch.setattr(sample_data, "get_settings", lambda: production)
    assert sample_data.main(["--password", PASSWORD]) == 1
    assert "--confirm-production" in capsys.readouterr().err


def test_short_password_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert sample_data.main(["--password", "short"]) == 1
    assert "8+ characters" in capsys.readouterr().err
