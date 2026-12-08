"""Staff notifications, mounted under `/api/v1/ops`: the dashboard feed (the bell); admin: alert
settings, WhatsApp status and the notification log (Phase 6a)."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES, RATE_LIMITED_RESPONSES, UPSTREAM_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ADMINS, ALL_ROLES, Role
from app.features.notifications import service
from app.features.notifications.models import Channel, DeliveryStatus
from app.features.notifications.schemas import (
    DashboardNotificationRead,
    EmailStatusRead,
    EmailTestSend,
    NotificationLogRead,
    NotificationSettingsRead,
    NotificationSettingsUpdate,
    WhatsAppQrRead,
    WhatsAppStatusRead,
    WhatsAppTestSend,
)

router = APIRouter(prefix="/notifications", tags=["ops-notifications"], responses=ERROR_RESPONSES)


@router.get("/feed", response_model=Page[DashboardNotificationRead])
async def list_feed(
    params: PageParams = Depends(page_params),
    unread: bool | None = None,
    user: CurrentUser = Depends(require_roles(*ALL_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> Page[DashboardNotificationRead]:
    entries, total = await service.list_feed(
        session, params, unread=unread, operations=user.role != Role.ACCOUNTANT
    )
    return Page(
        items=[DashboardNotificationRead.model_validate(e) for e in entries],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post(
    "/feed/{notification_id}/read",
    response_model=DashboardNotificationRead,
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def mark_read(
    notification_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> DashboardNotificationRead:
    return DashboardNotificationRead.model_validate(
        await service.mark_feed_read(session, notification_id)
    )


ADMIN = [Depends(require_roles(*ADMINS))]


@router.get("/settings", response_model=NotificationSettingsRead, dependencies=ADMIN)
async def get_settings(session: AsyncSession = Depends(get_session)) -> NotificationSettingsRead:
    return await service.get_settings_read(session)


@router.put("/settings", response_model=NotificationSettingsRead, dependencies=ADMIN)
async def update_settings(
    data: NotificationSettingsUpdate, session: AsyncSession = Depends(get_session)
) -> NotificationSettingsRead:
    return await service.update_settings(session, data)


@router.get("/whatsapp/status", response_model=WhatsAppStatusRead, dependencies=ADMIN)
async def whatsapp_status(session: AsyncSession = Depends(get_session)) -> WhatsAppStatusRead:
    """The alert number's WhatsApp connection, asked live from OpenWA."""
    return await service.whatsapp_status(session)


@router.post(
    "/whatsapp/connect",
    response_model=WhatsAppStatusRead,
    dependencies=ADMIN,
    responses=UPSTREAM_RESPONSES,
)
async def connect_whatsapp(session: AsyncSession = Depends(get_session)) -> WhatsAppStatusRead:
    """Start linking the alert number: then poll `/whatsapp/qr` and scan the code."""
    return await service.connect_whatsapp(session)


@router.get(
    "/whatsapp/qr", response_model=WhatsAppQrRead, dependencies=ADMIN, responses=UPSTREAM_RESPONSES
)
async def whatsapp_qr() -> WhatsAppQrRead:
    """The QR code to scan with WhatsApp → Linked devices (it changes every ~20 s)."""
    return await service.whatsapp_qr()


@router.post(
    "/whatsapp/disconnect",
    response_model=WhatsAppStatusRead,
    dependencies=ADMIN,
    responses=UPSTREAM_RESPONSES,
)
async def disconnect_whatsapp(session: AsyncSession = Depends(get_session)) -> WhatsAppStatusRead:
    """Unlink the alert number (to link another one)."""
    return await service.disconnect_whatsapp(session)


@router.post(
    "/whatsapp/test",
    response_model=NotificationLogRead,
    status_code=201,
    responses=RATE_LIMITED_RESPONSES,
)
async def send_whatsapp_test(
    data: WhatsAppTestSend | None = None,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> NotificationLogRead:
    """Send one test WhatsApp message now (to your own phone unless `phone` is given) and return
    it with its status: `sent` = OpenWA accepted it, `failed` = see `error`. At most 5 per 10
    minutes. Logged in `/log` like every message."""
    message = await service.send_whatsapp_test(session, user.id, data or WhatsAppTestSend())
    return NotificationLogRead.model_validate(message)


@router.get("/email/status", response_model=EmailStatusRead, dependencies=ADMIN)
async def email_status() -> EmailStatusRead:
    """Which mailbox emails are sent from (never the password)."""
    return service.email_status()


@router.post(
    "/email/test",
    response_model=NotificationLogRead,
    status_code=201,
    responses=RATE_LIMITED_RESPONSES,
)
async def send_email_test(
    data: EmailTestSend | None = None,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> NotificationLogRead:
    """Send one test email now (to your own address unless `to` is given) and return it with its
    status: `sent` = the mail server accepted it, `failed` = see `error`. At most 5 per 10
    minutes. Logged in `/log`."""
    entry = await service.send_email_test(session, user.id, data or EmailTestSend())
    return NotificationLogRead.model_validate(entry)


@router.get("/log", response_model=Page[NotificationLogRead], dependencies=ADMIN)
async def notification_log(
    params: PageParams = Depends(page_params),
    channel: Channel | None = None,
    status: DeliveryStatus | None = None,
    incident_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[NotificationLogRead]:
    """Every notification, newest first: WhatsApp attempts with status and error."""
    rows, total = await service.list_log(
        session, params, channel=channel, status=status, incident_id=incident_id
    )
    return Page(
        items=[NotificationLogRead.model_validate(r) for r in rows],
        total=total,
        page=params.page,
        limit=params.limit,
    )
