from datetime import timedelta
from typing import Any

from httpx import AsyncClient

from app.core.time import business_today
from app.features.users.models import User
from tests.conftest import auth_headers

CLIENT_ORDERS = "/api/v1/client/orders"
OPS_ORDERS = "/api/v1/ops/orders"


def tomorrow() -> str:
    return (business_today() + timedelta(days=1)).isoformat()


def yesterday() -> str:
    return (business_today() - timedelta(days=1)).isoformat()


def order_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "service_type": "cold_chain",
        "pickup_location": "Musanze dairy",
        "destination": "Kigali, Nyabugogo",
        "requested_collection_date": tomorrow(),
        "client_notes": "Collect before 8am",
        "min_temp_c": 2,
        "max_temp_c": 8,
        "lines": [
            {"description": "Fresh milk in cans", "quantity": "1,200 L"},
            {"description": "Yoghurt", "quantity": "80 crates"},
        ],
    }
    body.update(overrides)
    return body


def confirm_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "confirmed",
        "collection_date": tomorrow(),
        "driver_name": "Eric Nshuti",
        "driver_phone": "0788 111 222",
        "agreed_price_rwf": 450000,
    }
    body.update(overrides)
    return body


async def staff_order(http: AsyncClient, user: User, **overrides: Any) -> dict[str, Any]:
    body = order_body(contact_name="Walk-in Buyer", contact_phone="0788 999 000", **overrides)
    response = await http.post(OPS_ORDERS, json=body, headers=auth_headers(user))
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data
