"""Scheduled jobs for `notifications`, run by the worker process (app/worker.py)."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.db import get_session_factory
from app.features.notifications import service

logger = logging.getLogger(__name__)


async def send_whatsapp_queue() -> None:
    """One message per run at most, so sends stay spaced out (the service also checks the gap)."""
    async with get_session_factory()() as session:
        await service.send_next_whatsapp(session)


async def send_email_queue() -> None:
    async with get_session_factory()() as session:
        sent = await service.send_email_queue(session)
    if sent:
        logger.info("Sent %s email(s)", sent)


async def send_reminders() -> None:
    async with get_session_factory()() as session:
        rounds = await service.send_reminders(session)
    if rounds:
        logger.info("Queued %s WhatsApp reminder round(s)", rounds)


async def check_whatsapp_session() -> None:
    async with get_session_factory()() as session:
        status = await service.check_whatsapp_session(session)
    if status != "ready":
        logger.warning("WhatsApp (OpenWA) session status: %s", status)


def register(scheduler: AsyncIOScheduler) -> None:
    common = {"replace_existing": True, "max_instances": 1, "coalesce": True}
    scheduler.add_job(
        send_whatsapp_queue, "interval", seconds=5, id="notifications.send_whatsapp", **common
    )
    scheduler.add_job(
        send_email_queue, "interval", seconds=15, id="notifications.send_email", **common
    )
    scheduler.add_job(
        send_reminders, "interval", seconds=60, id="notifications.send_reminders", **common
    )
    scheduler.add_job(
        check_whatsapp_session,
        "interval",
        minutes=5,
        id="notifications.check_whatsapp",
        **common,
    )
