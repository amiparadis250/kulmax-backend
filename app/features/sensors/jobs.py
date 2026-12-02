"""Scheduled jobs for `sensors`, run by the worker process (app/worker.py)."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.db import get_session_factory
from app.features.sensors import service

logger = logging.getLogger(__name__)


async def check_offline_sensors() -> None:
    async with get_session_factory()() as session:
        event = await service.detect_offline(session)
    if event.items:
        logger.warning("Sensors offline: %s", ", ".join(str(i.sensor_id) for i in event.items))


def register(scheduler: AsyncIOScheduler) -> None:
    scheduler.add_job(
        check_offline_sensors,
        "interval",
        seconds=60,
        id="sensors.check_offline",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
