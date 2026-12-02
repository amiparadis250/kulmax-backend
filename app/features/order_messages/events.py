"""Events published by `order_messages` (consumed by `notifications`)."""

import uuid
from dataclasses import dataclass
from typing import Literal

ORDER_MESSAGE_CREATED = "order_message.created"


@dataclass(frozen=True)
class OrderMessageCreated:
    message_id: uuid.UUID
    order_id: uuid.UUID
    reference: str
    client_id: uuid.UUID | None
    sender_type: Literal["client", "staff"]
    sender_name: str
