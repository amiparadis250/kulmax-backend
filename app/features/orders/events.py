"""Events published by `orders` (consumed by `notifications`). Never carry internal notes."""

import uuid
from dataclasses import dataclass
from typing import Literal

ORDER_CREATED = "order.created"
ORDER_STATUS_CHANGED = "order.status_changed"

Actor = Literal["client", "staff"]


@dataclass(frozen=True)
class OrderCreated:
    order_id: uuid.UUID
    reference: str
    source: str
    client_id: uuid.UUID | None
    contact_name: str
    company_name: str | None
    actor_type: Actor
    actor_id: uuid.UUID


@dataclass(frozen=True)
class OrderStatusChanged:
    order_id: uuid.UUID
    reference: str
    client_id: uuid.UUID | None
    contact_name: str
    company_name: str | None
    old_status: str
    new_status: str
    actor_type: Actor
    actor_id: uuid.UUID
    reason: str | None
