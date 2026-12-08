"""Reports (docs/specs/reports.md): roles, Kigali day ranges, totals, temperature buckets."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.time import business_day_start_utc, business_today
from app.features.users.models import User
from tests.conftest import auth_headers
from tests.features.orders.conftest import OPS_ORDERS, confirm_body, staff_order
from tests.fleet import make_api_key, make_truck, payload, reading, send

REPORTS = "/api/v1/ops/reports"
TODAY = business_today()
YESTERDAY = TODAY - timedelta(days=1)
ALL = ["orders", "sales", "incidents", "offline-periods"]

CATEGORY: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _categories(sale_categories: dict[str, str]) -> None:
    CATEGORY.update(sale_categories)


def _range(first: Any = TODAY, last: Any = TODAY) -> dict[str, str]:
    return {"from": str(first), "to": str(last)}


async def _sale(http: AsyncClient, user: User, truck: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "vehicle_id": truck,
        "sale_date": TODAY.isoformat(),
        "origin": "Musanze",
        "destination": "Kigali",
        "amount": 100000,
        "payment_method": "mobile_money",
        "category_id": CATEGORY["Fresh"],
        **overrides,
    }
    r = await http.post("/api/v1/ops/sales", json=body, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


# --- roles ------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ALL)
async def test_staff_gets_403_on_every_report(client: AsyncClient, staff: User, kind: str) -> None:
    r = await client.get(f"{REPORTS}/{kind}", params=_range(), headers=auth_headers(staff))
    assert r.status_code == 403


async def test_staff_gets_403_on_temperatures(
    client: AsyncClient, admin: User, staff: User
) -> None:
    truck = await make_truck(client, admin)
    r = await client.get(
        f"{REPORTS}/temperatures",
        params={**_range(), "vehicle_id": truck},
        headers=auth_headers(staff),
    )
    assert r.status_code == 403


@pytest.mark.parametrize("kind", ALL)
async def test_admin_gets_every_report(client: AsyncClient, admin: User, kind: str) -> None:
    r = await client.get(f"{REPORTS}/{kind}", params=_range(), headers=auth_headers(admin))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("kind", ALL)
async def test_accountant_gets_sales_only(client: AsyncClient, accountant: User, kind: str) -> None:
    r = await client.get(f"{REPORTS}/{kind}", params=_range(), headers=auth_headers(accountant))
    assert r.status_code == (200 if kind == "sales" else 403)


# --- ranges -----------------------------------------------------------------------------------


async def test_from_after_to_is_422(client: AsyncClient, admin: User) -> None:
    r = await client.get(
        f"{REPORTS}/sales", params=_range(TODAY, YESTERDAY), headers=auth_headers(admin)
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_range"


async def test_range_over_a_year_is_422(client: AsyncClient, admin: User) -> None:
    r = await client.get(
        f"{REPORTS}/sales",
        params=_range(TODAY - timedelta(days=366), TODAY),
        headers=auth_headers(admin),
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "range_too_long"


async def test_to_defaults_to_today(client: AsyncClient, admin: User) -> None:
    await _sale(client, admin, await make_truck(client, admin))
    r = await client.get(
        f"{REPORTS}/sales", params={"from": str(YESTERDAY)}, headers=auth_headers(admin)
    )
    assert r.status_code == 200
    assert len(r.json()["rows"]) == 1


# --- sales ------------------------------------------------------------------------------------


async def test_sales_totals_match_rows(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    other = await make_truck(client, admin, plate="RAB123C")
    await _sale(client, admin, truck, amount=100000)
    await _sale(client, admin, truck, amount=50000, payment_method="cash")
    await _sale(client, admin, other, amount=20000, payment_method="cash")
    await _sale(client, admin, truck, amount=999, sale_date=YESTERDAY.isoformat())  # not in range

    r = await client.get(f"{REPORTS}/sales", params=_range(), headers=auth_headers(admin))
    body = r.json()
    assert len(body["rows"]) == 3
    assert body["grand_total"] == sum(s["amount"] for s in body["rows"]) == 170000
    assert body["totals_by_vehicle"] == [
        {"vehicle_id": truck, "plate": "RAE451B", "total": 150000},
        {"vehicle_id": other, "plate": "RAB123C", "total": 20000},
    ]
    assert body["totals_by_payment_method"] == [
        {"payment_method": "mobile_money", "total": 100000},
        {"payment_method": "cash", "total": 70000},
    ]


async def test_sales_filters(client: AsyncClient, admin: User) -> None:
    truck = await make_truck(client, admin)
    await _sale(client, admin, truck, amount=100000)
    await _sale(client, admin, truck, amount=20000, payment_method="cash")
    r = await client.get(
        f"{REPORTS}/sales",
        params={**_range(), "payment_method": "cash"},
        headers=auth_headers(admin),
    )
    assert r.json()["grand_total"] == 20000


# --- orders -----------------------------------------------------------------------------------


async def test_orders_report_counts_and_lifecycle(
    client: AsyncClient, admin: User, staff: User
) -> None:
    confirmed = await staff_order(client, staff)
    r = await client.post(
        f"{OPS_ORDERS}/{confirmed['id']}/status", json=confirm_body(), headers=auth_headers(staff)
    )
    assert r.status_code == 200, r.text
    await staff_order(client, staff, service_type="other", min_temp_c=None, max_temp_c=None)

    r = await client.get(f"{REPORTS}/orders", params=_range(), headers=auth_headers(admin))
    body = r.json()
    assert len(body["rows"]) == 2
    assert body["counts_by_status"] == {
        "pending": 1,
        "confirmed": 1,
        "dispatched": 0,
        "delivered": 0,
        "rejected": 0,
        "cancelled": 0,
    }
    assert body["counts_by_service_type"] == {"cold_chain": 1, "other": 1}
    row = next(o for o in body["rows"] if o["id"] == confirmed["id"])
    assert row["confirmed_at"] is not None
    assert row["reference"] == confirmed["reference"]

    # Created today: a report that ends yesterday has none of them.
    r = await client.get(
        f"{REPORTS}/orders", params=_range(YESTERDAY, YESTERDAY), headers=auth_headers(admin)
    )
    assert r.json()["rows"] == []


# --- temperatures -----------------------------------------------------------------------------


async def test_temperature_buckets_min_avg_max_on_kigali_days(
    client: AsyncClient, admin: User
) -> None:
    truck = await make_truck(client, admin)
    token = await make_api_key(client, admin)
    midnight = business_day_start_utc(TODAY)  # Kigali midnight that starts today, in UTC
    readings = [
        reading(midnight - timedelta(minutes=70), temp=3.0),
        reading(midnight - timedelta(minutes=50), temp=5.0),
        reading(midnight - timedelta(minutes=10), temp=7.5),
    ]
    r = await send(client, token, payload(readings))
    assert r.status_code in (200, 202), r.text

    r = await client.get(
        f"{REPORTS}/temperatures",
        params={**_range(YESTERDAY, TODAY), "vehicle_id": truck, "bucket": "1d"},
        headers=auth_headers(admin),
    )
    body = r.json()
    assert r.status_code == 200, r.text
    [day] = body["buckets"]
    assert (day["min"], day["max"], day["count"]) == (3.0, 7.5, 3)
    assert day["avg"] == 5.2  # 15.5 / 3, to 0.1 °C
    assert day["bucket_start"].startswith(
        business_day_start_utc(YESTERDAY).isoformat().replace("+00:00", "")
    )

    hourly = await client.get(
        f"{REPORTS}/temperatures",
        params={**_range(YESTERDAY, TODAY), "vehicle_id": truck, "bucket": "1h"},
        headers=auth_headers(admin),
    )
    assert [b["count"] for b in hourly.json()["buckets"]] == [1, 2]

    # The readings are before Kigali midnight: a report for today alone has none.
    r = await client.get(
        f"{REPORTS}/temperatures",
        params={**_range(), "vehicle_id": truck},
        headers=auth_headers(admin),
    )
    assert r.json()["buckets"] == []


async def test_temperatures_need_a_vehicle(client: AsyncClient, admin: User) -> None:
    r = await client.get(f"{REPORTS}/temperatures", params=_range(), headers=auth_headers(admin))
    assert r.status_code == 422
