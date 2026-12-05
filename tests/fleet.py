"""Helpers for the fleet tests (trucks, API keys, gateway payloads, dispatched orders)."""

from datetime import datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utcnow
from app.features.orders.models import Order
from app.features.users.models import User
from tests.conftest import auth_headers
from tests.features.orders.conftest import OPS_ORDERS, confirm_body, order_body

INGEST = "/api/v1/ingest/readings"


async def make_truck(
    http: AsyncClient, admin: User, plate: str = "RAE451B", type_: str = "cold_chain"
) -> str:
    r = await http.post(
        "/api/v1/ops/vehicles", json={"plate": plate, "type": type_}, headers=auth_headers(admin)
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def make_api_key(http: AsyncClient, admin: User, mode: str = "live") -> str:
    """A gateway API key (api_keys.md); returns the key itself."""
    r = await http.post(
        "/api/v1/ops/api-keys",
        json={"name": "Hardware company", "mode": mode},
        headers=auth_headers(admin),
    )
    assert r.status_code == 201, r.text
    return str(r.json()["key"])


def reading(
    at: datetime,
    temp: float = 4.2,
    *,
    lat: float | None = -1.9441,
    lng: float | None = 30.0619,
    speed: float = 48,
    door: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "measured_at": at.isoformat().replace("+00:00", "Z"),
        "temp_c": temp,
        "humidity_pct": 70,
        "door_open": door,
        "cooling_on": True,
        "location": None if lat is None else {"lat": lat, "lng": lng, "speed_kmh": speed},
        "battery_pct": 88,
        "power_source": "vehicle",
        "signal_dbm": -77,
    }
    body.update(extra)
    return body


def payload(
    readings: list[dict[str, Any]], device_id: str = "THS-00017", plate: str = "RAE 451 B"
) -> dict[str, Any]:
    return {
        "device_id": device_id,
        "vehicle_plate": plate,
        "firmware": "1.4.2",
        "readings": readings,
    }


def minutes_ago(n: float) -> datetime:
    return utcnow() - timedelta(minutes=n)


async def send(http: AsyncClient, key: str, body: dict[str, Any]) -> Any:
    return await http.post(INGEST, json=body, headers={"X-Api-Key": key})


async def dispatched_order(
    http: AsyncClient, staff: User, vehicle_id: str, *, min_c: float = 2, max_c: float = 8
) -> dict[str, Any]:
    """A cold-chain order on the truck, confirmed and dispatched (its limits drive alerts)."""
    h = auth_headers(staff)
    order = (
        await http.post(
            OPS_ORDERS,
            json=order_body(
                contact_name="Walk-in",
                contact_phone="0788999000",
                min_temp_c=min_c,
                max_temp_c=max_c,
            ),
            headers=h,
        )
    ).json()
    r = await http.post(f"{OPS_ORDERS}/{order['id']}/status", json=confirm_body(), headers=h)
    assert r.status_code == 200, r.text
    r = await http.post(
        f"{OPS_ORDERS}/{order['id']}/status",
        json={"status": "dispatched", "vehicle_id": vehicle_id},
        headers=h,
    )
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()
    return data


async def backdate_dispatch(session: AsyncSession, order_id: str, minutes: float = 60) -> None:
    """Move an order's dispatch into the past, so readings from earlier minutes belong to its
    trip (readings are matched to orders by time)."""
    await session.execute(
        update(Order).where(Order.id == order_id).values(dispatched_at=minutes_ago(minutes))
    )
    await session.flush()
