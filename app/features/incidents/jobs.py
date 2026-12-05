"""Scheduled jobs for `incidents`, run by the worker process (app/worker.py)."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.db import get_session_factory
from app.features.incidents import service

logger = logging.getLogger(__name__)


async def check_no_data() -> None:
    async with get_session_factory()() as session:
        opened = await service.check_no_data(session)
    if opened:
        logger.warning("No data from: %s", ", ".join(str(i.vehicle_id) for i in opened))


def register(scheduler: AsyncIOScheduler) -> None:
    scheduler.add_job(
        check_no_data,
        "interval",
        seconds=60,
        id="incidents.check_no_data",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
