"""Event handlers of `incidents` (registered on import, see the package `__init__`)."""

from app.core import events
from app.core.db import handler_session
from app.features.incidents import service
from app.features.readings.events import READING_RECORDED, ReadingRecorded
from app.features.sensors.events import SENSORS_OFFLINE_DETECTED, SensorsOfflineDetected


@events.subscribe(READING_RECORDED)
async def on_reading(event: ReadingRecorded) -> None:
    async with handler_session() as session:
        await service.evaluate_reading(session, event)


@events.subscribe(SENSORS_OFFLINE_DETECTED)
async def on_offline(event: SensorsOfflineDetected) -> None:
    async with handler_session() as session:
        await service.open_offline(session, event)
