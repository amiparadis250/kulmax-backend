"""Events published by `sales` (consumed by `notifications`)."""

import uuid
from dataclasses import dataclass
from datetime import date

SALE_RECORDED = "sale.recorded"


@dataclass(frozen=True)
class SaleRecorded:
    sale_id: uuid.UUID
    order_id: uuid.UUID | None
    client_id: uuid.UUID | None
    amount: float
    sale_date: date
    payment_method: str
