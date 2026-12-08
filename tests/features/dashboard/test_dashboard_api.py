"""GET /api/v1/ops/dashboard (docs/specs/dashboard.md)."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app import sample_data
from app.core.roles import Role
from app.core.time import business_today
from tests.conftest import MakeUser, auth_headers

URL = "/api/v1/ops/dashboard"


async def _dashboard(client: AsyncClient, user: Any) -> dict[str, Any]:
    response = await client.get(URL, headers=auth_headers(user))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_needs_a_token(client: AsyncClient) -> None:
    assert (await client.get(URL)).status_code == 401


@pytest.mark.parametrize(
    ("role", "fleet", "money"),
    [(Role.ADMIN, True, True), (Role.STAFF, True, False), (Role.ACCOUNTANT, False, True)],
)
async def test_sections_follow_the_role(
    client: AsyncClient, make_user: MakeUser, role: Role, fleet: bool, money: bool
) -> None:
    body = await _dashboard(client, await make_user(role))

    assert (body["vehicles"] is not None) is fleet
    assert (body["active_incidents"] is not None) is fleet
    assert (body["recent_sales"] is not None) is money
    assert (body["sales_today_total"] is not None) is money
    assert set(body["orders_by_status"]) == {
        "pending",
        "confirmed",
        "dispatched",
        "delivered",
        "rejected",
        "cancelled",
    }


async def test_figures_from_the_sample_data(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    await sample_data.seed(session, "sample-pass-1")
    admin = await make_user(Role.ADMIN)

    body = await _dashboard(client, admin)

    counts = body["orders_by_status"]
    # Open work, whenever it started; final statuses reached today (the seed ran today).
    assert (counts["pending"], counts["confirmed"], counts["dispatched"]) == (3, 3, 3)
    assert (counts["delivered"], counts["rejected"], counts["cancelled"]) == (4, 1, 1)
    assert len(body["new_client_orders"]) >= 1
    assert all(o["status"] == "pending" for o in body["new_client_orders"])
    sales = body["recent_sales"]
    assert len(sales) == 6
    today = business_today().isoformat()
    assert body["sales_today_total"] == sum(s["amount"] for s in sales if s["sale_date"] == today)
    plates = {t["plate"] for t in body["vehicles"]}
    assert plates == {"RAS901S", "RAS902S", "RAS903S", "RAS904S"}  # cold-chain trucks only
    breach = [t for t in body["vehicles"] if t["has_active_incident"]]
    assert breach
    assert {i["type"] for i in body["active_incidents"]} == {"high", "cooling_off"}
