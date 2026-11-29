"""Scheduled jobs for `clients`, run by the worker process (app/worker.py)."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.db import get_session_factory
from app.features.clients import service

logger = logging.getLogger(__name__)


async def cleanup_stale_tokens() -> None:
    async with get_session_factory()() as session:
        await service.cleanup_stale_tokens(session)
    logger.info("Cleaned up stale client tokens and rate-limit events")


def register(scheduler: AsyncIOScheduler) -> None:
    scheduler.add_job(
        cleanup_stale_tokens,
        "cron",
        hour=2,
        minute=30,
        id="clients.cleanup_stale_tokens",
        replace_existing=True,
    )
