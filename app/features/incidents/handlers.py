"""Event handlers of `incidents` (registered on import, see the package `__init__`)."""

from app.core import events
from app.core.db import handler_session
from app.features.incidents import service
from app.features.orders.events import ORDER_STATUS_CHANGED, OrderStatusChanged
from app.features.readings.events import READING_RECORDED, ReadingRecorded


@events.subscribe(READING_RECORDED)
async def on_reading(event: ReadingRecorded) -> None:
    async with handler_session() as session:
        await service.evaluate_reading(session, event)


@events.subscribe(ORDER_STATUS_CHANGED)
async def on_order_status(event: OrderStatusChanged) -> None:
    async with handler_session() as session:
        await service.close_no_data_on_delivery(session, event)
