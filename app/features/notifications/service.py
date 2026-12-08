"""Business rules for `notifications`; the only module other features may call.

The staff dashboard feed (the bell), queued client emails, and staff WhatsApp alerts with
reminders (Phase 6a). See docs/specs/notifications.md.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core.config import get_settings
from app.core.errors import BusinessRuleError, NotFoundError, UpstreamError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.incidents import service as incidents_service
from app.features.incidents.models import IncidentStatus
from app.features.incidents.schemas import IncidentRead
from app.features.notifications import alerts, email_html, repository
from app.features.notifications.mailer import EmailSender, get_email_sender, sender_address
from app.features.notifications.mailer import backend_name as email_backend
from app.features.notifications.models import (
    Channel,
    DeliveryStatus,
    Notification,
    NotificationKind,
)
from app.features.notifications.schemas import (
    EmailStatusRead,
    EmailTestSend,
    NotificationSettingsRead,
    NotificationSettingsUpdate,
    WhatsAppQrRead,
    WhatsAppStatusRead,
    WhatsAppTestSend,
)
from app.features.notifications.whatsapp import (
    READY,
    Notifier,
    SessionInfo,
    WhatsAppGatewayError,
    backend_name,
    chat_id,
    get_notifier,
)
from app.features.users import service as users_service

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=1)
# The bell's alert entries are for operations (ADR 0007): the accountant does not see them.
OPERATIONS_ONLY = (NotificationKind.ALERT, NotificationKind.REMINDER, NotificationKind.SYSTEM)


async def add_feed_entry(
    session: AsyncSession,
    *,
    kind: NotificationKind,
    template: str,
    subject: str,
    message: str,
    order_id: uuid.UUID | None = None,
    incident_id: uuid.UUID | None = None,
) -> Notification:
    """A dashboard notification for every staff member (one shared read marker)."""
    now = utcnow()
    entry = Notification(
        kind=kind,
        template=template,
        channel=Channel.DASHBOARD,
        subject=subject,
        message=message,
        order_id=order_id,
        incident_id=incident_id,
        status=DeliveryStatus.SENT,
        attempts=1,
        sent_at=now,
    )
    session.add(entry)
    await session.commit()
    return entry


async def list_feed(
    session: AsyncSession,
    params: PageParams,
    *,
    unread: bool | None = None,
    operations: bool = True,
) -> tuple[Sequence[Notification], int]:
    """`operations=False` (the accountant) hides incident alerts and system entries."""
    return await repository.list_feed(
        session,
        unread=unread,
        offset=params.offset,
        limit=params.limit,
        hide_kinds=() if operations else OPERATIONS_ONLY,
    )


async def mark_feed_read(session: AsyncSession, notification_id: uuid.UUID) -> Notification:
    entry = await repository.get_feed_entry(session, notification_id)
    if entry is None:
        raise NotFoundError("Notification not found")
    if entry.read_at is None:
        entry.read_at = utcnow()
        await session.commit()
        await session.refresh(entry)
    return entry


async def mark_order_feed_read(
    session: AsyncSession, order_id: uuid.UUID, *, template: str
) -> None:
    """Reading an order's messages also clears its "new message" bell entries."""
    await repository.mark_order_feed_read(session, order_id, template, utcnow())
    await session.commit()


async def queue_client_email(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    address: str,
    template: str,
    subject: str,
    message: str,
    order_id: uuid.UUID | None = None,
) -> Notification:
    """Queue an order email to a client; the worker's `send_email_queue` sends it."""
    return await queue_email(
        session,
        kind=NotificationKind.CLIENT_ORDER,
        template=template,
        address=address,
        subject=subject,
        message=message,
        recipient_client_id=client_id,
        order_id=order_id,
    )


# --- email ---------------------------------------------------------------------------------------


REDACTED = "[redacted]"


async def queue_email(
    session: AsyncSession,
    *,
    kind: NotificationKind,
    template: str,
    address: str,
    subject: str,
    message: str,
    sensitive: bool = False,
    recipient_user_id: uuid.UUID | None = None,
    recipient_client_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
) -> Notification:
    """Log one email as `queued` (commits). `sensitive` emails (confirm / reset links) have their
    text replaced by `[redacted]` once sent or given up on."""
    entry = Notification(
        kind=kind,
        template=template,
        channel=Channel.EMAIL,
        sensitive=sensitive,
        recipient_user_id=recipient_user_id,
        recipient_client_id=recipient_client_id,
        recipient_address=address,
        subject=subject,
        message=message,
        order_id=order_id,
        status=DeliveryStatus.QUEUED,
        attempts=0,
        send_after=utcnow(),
    )
    session.add(entry)
    await session.commit()
    return entry


async def send_email(
    session: AsyncSession,
    entry: Notification,
    *,
    now: datetime | None = None,
    sender: EmailSender | None = None,
) -> bool:
    """One attempt at a queued email (commits). A failure is retried by the worker a minute later,
    up to 3 attempts. Returns True when the mail server accepted it."""
    now = now or utcnow()
    if entry.recipient_address is None or entry.subject is None:
        entry.status = DeliveryStatus.FAILED
        entry.error = "No address or subject"
        await session.commit()
        return False
    result = await (sender or get_email_sender()).send(
        entry.recipient_address,
        entry.subject,
        entry.message,
        email_html.render(entry.template, entry.subject, entry.message),
    )
    entry.attempts += 1
    what = f"'{entry.subject}' ({entry.template}) to {entry.recipient_address}"
    if result.ok:
        entry.status = DeliveryStatus.SENT
        entry.sent_at = now
        entry.error = None
        if email_backend() == "fake":
            logger.info("Email NOT really sent (EMAIL_BACKEND=fake): %s", what)
        else:
            logger.info("Email sent: %s", what)
    else:
        entry.error = result.error
        if entry.attempts >= MAX_ATTEMPTS:
            entry.status = DeliveryStatus.FAILED
            logger.warning("Email FAILED, giving up: %s: %s", what, result.error)
        else:
            entry.send_after = now + RETRY_AFTER
            logger.warning(
                "Email FAILED (attempt %s of %s, retried by the worker): %s: %s",
                entry.attempts,
                MAX_ATTEMPTS,
                what,
                result.error,
            )
    if entry.sensitive and entry.status != DeliveryStatus.QUEUED:
        entry.message = REDACTED
    await session.commit()
    return result.ok


async def send_email_queue(
    session: AsyncSession,
    now: datetime | None = None,
    sender: EmailSender | None = None,
    batch: int = 20,
) -> int:
    """The worker's email job: send the queued emails that are due. Returns how many went out."""
    now = now or utcnow()
    sent = 0
    for entry in await repository.due_emails(session, now, batch):
        sent += await send_email(session, entry, now=now, sender=sender)
    await session.commit()
    return sent


def email_status() -> EmailStatusRead:
    settings = get_settings()
    smtp = email_backend() == "smtp"
    return EmailStatusRead(
        backend=email_backend(),
        from_address=sender_address() or None,
        from_name=settings.email_from_name,
        smtp_host=settings.smtp_host if smtp else None,
    )


EMAIL_TEST_TEXT = (
    "This is a test email from Kulmax: emails from this address work.\n\n"
    "Client account emails (confirm email, reset password) and order emails are sent from it."
)


async def send_email_test(
    session: AsyncSession, user_id: uuid.UUID, data: EmailTestSend
) -> Notification:
    """Send one email right now (to your own address unless `to` is given) and log it."""
    await rate_limit.hit(session, f"email_test:{user_id}", limit=TEST_LIMIT, window=TEST_WINDOW)
    address = data.to or (await users_service.get_user(session, user_id)).email
    entry = await queue_email(
        session,
        kind=NotificationKind.SYSTEM,
        template="email_test",
        address=address,
        subject="Kulmax test email",
        message=EMAIL_TEST_TEXT,
        recipient_user_id=user_id if data.to is None else None,
    )
    ok = await send_email(session, entry)
    if not ok:
        # A test is one attempt: show the error now, don't retry it in the background.
        entry.status = DeliveryStatus.FAILED
        await session.commit()
    await session.refresh(entry)
    return entry


# --- settings ------------------------------------------------------------------------------------


async def get_settings_read(session: AsyncSession) -> NotificationSettingsRead:
    row = await repository.settings(session)
    await session.commit()
    return NotificationSettingsRead.model_validate(row)


async def update_settings(
    session: AsyncSession, data: NotificationSettingsUpdate
) -> NotificationSettingsRead:
    row = await repository.settings(session)
    changes = data.model_dump(exclude_unset=True)
    nulls = [name for name, value in changes.items() if value is None]
    if nulls:
        raise BusinessRuleError(
            "Request validation failed",
            code="validation_error",
            details={"fields": dict.fromkeys(nulls, "Cannot be empty")},
        )
    for name, value in changes.items():
        setattr(row, name, value)
    await session.commit()
    return NotificationSettingsRead.model_validate(row)


# --- linking the alert number (admin, staff app → Settings → Notifications) ----------------------


def _status_read(info: SessionInfo, checked_at: datetime) -> WhatsAppStatusRead:
    return WhatsAppStatusRead(
        connected=info.status == READY,
        status=info.status,
        phone=info.phone,
        name=info.name,
        error=info.error,
        backend=backend_name(),
        checked_at=checked_at,
    )


async def whatsapp_status(session: AsyncSession) -> WhatsAppStatusRead:
    """Asked live from OpenWA (and remembered, like the worker's check)."""
    now = utcnow()
    info = await get_notifier().session_info()
    await _record_session_status(session, info.status, now)
    return _status_read(info, now)


async def connect_whatsapp(session: AsyncSession) -> WhatsAppStatusRead:
    """Create (first time) and start the OpenWA session; the QR code to scan follows."""
    now = utcnow()
    try:
        info = await get_notifier().connect()
    except WhatsAppGatewayError as exc:
        raise UpstreamError(str(exc), code="whatsapp_gateway_error") from exc
    await _record_session_status(session, info.status, now)
    return _status_read(info, now)


async def whatsapp_qr() -> WhatsAppQrRead:
    notifier = get_notifier()
    try:
        qr = await notifier.qr_code()
    except WhatsAppGatewayError as exc:
        raise UpstreamError(str(exc), code="whatsapp_gateway_error") from exc
    status = (await notifier.session_info()).status
    return WhatsAppQrRead(qr_code=qr if status != READY else None, status=status)


async def disconnect_whatsapp(session: AsyncSession) -> WhatsAppStatusRead:
    """Unlink the phone so another number can be linked. Alerts stay in the bell meanwhile."""
    now = utcnow()
    try:
        info = await get_notifier().disconnect()
    except WhatsAppGatewayError as exc:
        raise UpstreamError(str(exc), code="whatsapp_gateway_error") from exc
    await _record_session_status(session, info.status, now)
    return _status_read(info, now)


TEST_TEXT = "Kulmax test message: WhatsApp alerts from this number work."
TEST_LIMIT = 5  # per admin per 10 minutes: protects the number from being flagged as spam
TEST_WINDOW = timedelta(minutes=10)


async def send_whatsapp_test(
    session: AsyncSession, user_id: uuid.UUID, data: WhatsAppTestSend
) -> Notification:
    """Send one WhatsApp message right now (not through the worker's queue) and log it, so an
    admin can check the linked number works. Sent even when WhatsApp alerts are switched off."""
    phone = data.phone
    if phone is None:
        phone = (await users_service.get_user(session, user_id)).phone
        if not phone:
            raise BusinessRuleError(
                "Your account has no phone number: add one, or send `phone`",
                code="no_phone",
            )
    target = chat_id(phone)
    if target is None:
        raise BusinessRuleError("This is not a valid phone number", code="invalid_phone")
    await rate_limit.hit(session, f"whatsapp_test:{user_id}", limit=TEST_LIMIT, window=TEST_WINDOW)
    now = utcnow()
    message = Notification(
        kind=NotificationKind.SYSTEM,
        template="whatsapp_test",
        channel=Channel.WHATSAPP,
        recipient_user_id=user_id if data.phone is None else None,
        recipient_address=target,
        subject="WhatsApp test",
        message=data.text or TEST_TEXT,
        status=DeliveryStatus.FAILED,  # until OpenWA accepts it; never picked up by the worker
        attempts=1,
    )
    session.add(message)
    await session.flush()
    result = await get_notifier().send(target, message.message, str(message.id))
    if result.ok:
        message.status = DeliveryStatus.SENT
        message.sent_at = now
    else:
        message.error = result.error
    await session.commit()
    await session.refresh(message)
    return message


async def list_log(
    session: AsyncSession,
    params: PageParams,
    *,
    channel: Channel | None = None,
    status: DeliveryStatus | None = None,
    incident_id: uuid.UUID | None = None,
) -> tuple[Sequence[Notification], int]:
    return await repository.list_log(
        session,
        channel=channel,
        status=status,
        incident_id=incident_id,
        offset=params.offset,
        limit=params.limit,
    )


# --- staff WhatsApp alerts -----------------------------------------------------------------------


async def queue_whatsapp(
    session: AsyncSession,
    *,
    kind: NotificationKind,
    template: str,
    subject: str,
    text: str,
    incident_id: uuid.UUID | None,
    order_id: uuid.UUID | None,
    group_key: str | None = None,
) -> int:
    """One queued WhatsApp message per alert recipient (no commit). Returns how many."""
    settings = await repository.settings(session)
    if not settings.whatsapp_enabled:
        return 0
    now = utcnow()
    queued = 0
    for user in await users_service.alert_recipients(session):
        target = chat_id(user.phone or "")
        if target is None:
            continue
        session.add(
            Notification(
                kind=kind,
                template=template,
                channel=Channel.WHATSAPP,
                recipient_user_id=user.id,
                recipient_address=target,
                subject=subject,
                message=text,
                incident_id=incident_id,
                order_id=order_id,
                group_key=group_key,
                status=DeliveryStatus.QUEUED,
                attempts=0,
                send_after=now,
            )
        )
        queued += 1
    return queued


async def _alert(
    session: AsyncSession,
    incident: IncidentRead,
    *,
    kind: NotificationKind,
    template: str,
    subject: str,
    text: str,
    group_key: str | None = None,
    bell: bool = True,
) -> None:
    await queue_whatsapp(
        session,
        kind=kind,
        template=template,
        subject=subject,
        text=text,
        incident_id=incident.id,
        order_id=incident.order_id,
        group_key=group_key,
    )
    if bell:
        await add_feed_entry(  # commits the queued messages too
            session,
            kind=kind,
            template=template,
            subject=subject,
            message=text,
            order_id=incident.order_id,
            incident_id=incident.id,
        )
    else:
        await session.commit()


async def alert_opened(
    session: AsyncSession, incident_ids: Sequence[uuid.UUID], grouped: bool
) -> None:
    """New incidents: an alert per incident, or one grouped No data alert for a check run."""
    incidents = await incidents_service.to_read(
        session, [await incidents_service.get_incident(session, i) for i in incident_ids]
    )
    if grouped and len(incidents) > 1:
        first = incidents[0]
        text = alerts.grouped_no_data(incidents)
        await queue_whatsapp(
            session,
            kind=NotificationKind.ALERT,
            template="incident_no_data_grouped",
            subject=f"No data from {len(incidents)} trucks",
            text=text,
            incident_id=first.id,
            order_id=first.order_id,
        )
        for i in incidents:
            await add_feed_entry(
                session,
                kind=NotificationKind.ALERT,
                template="incident_opened",
                subject=f"{alerts.SUBJECT[i.type]} · {alerts.plate(i.vehicle_plate)}",
                message=alerts.alert(i),
                order_id=i.order_id,
                incident_id=i.id,
            )
        return
    for i in incidents:
        await _alert(
            session,
            i,
            kind=NotificationKind.ALERT,
            template="incident_opened",
            subject=f"{alerts.SUBJECT[i.type]} · {alerts.plate(i.vehicle_plate)}",
            text=alerts.alert(i),
        )


async def alert_recovered(session: AsyncSession, incident_id: uuid.UUID) -> None:
    [incident] = await incidents_service.to_read(
        session, [await incidents_service.get_incident(session, incident_id)]
    )
    await _alert(
        session,
        incident,
        kind=NotificationKind.ALERT,
        template="incident_recovered",
        subject=f"Back to normal · {alerts.plate(incident.vehicle_plate)}",
        text=alerts.recovered(incident),
    )


async def send_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    """The worker's reminder job: open (not yet acknowledged) incidents get a reminder round
    every `reminder_interval_minutes`, at most `max_whatsapp_reminders`. Returns rounds sent."""
    now = now or utcnow()
    settings = await repository.settings(session)
    if not settings.whatsapp_enabled or settings.max_whatsapp_reminders == 0:
        await session.commit()
        return 0
    every = timedelta(minutes=settings.reminder_interval_minutes)
    most = settings.max_whatsapp_reminders
    open_ones = [
        i for i in await incidents_service.active(session) if i.status == IncidentStatus.OPEN
    ]
    rounds_sent = 0
    for incident in await incidents_service.to_read(session, open_ones):
        done = await repository.reminder_rounds(session, incident.id)
        if done >= most or now < incident.opened_at + every * (done + 1):
            continue
        await _alert(
            session,
            incident,
            kind=NotificationKind.REMINDER,
            template="incident_reminder",
            subject=f"Reminder · {alerts.SUBJECT[incident.type]}",
            text=alerts.reminder(incident, done + 1, most),
            group_key=f"reminder:{incident.id}:{done + 1}",
            bell=False,
        )
        rounds_sent += 1
    await session.commit()
    return rounds_sent


async def send_next_whatsapp(
    session: AsyncSession, now: datetime | None = None, notifier: Notifier | None = None
) -> bool:
    """Send the oldest due WhatsApp message, never closer than the configured gap to the last
    one. Returns True when a message was attempted."""
    now = now or utcnow()
    gap = timedelta(seconds=get_settings().whatsapp_send_gap_seconds)
    last = await repository.last_whatsapp_sent_at(session)
    if last is not None and now - last < gap:
        return False
    message = await repository.next_due_whatsapp(session, now)
    if message is None or message.recipient_address is None:
        await session.commit()
        return False
    result = await (notifier or get_notifier()).send(
        message.recipient_address, message.message, str(message.id)
    )
    message.attempts += 1
    if result.ok:
        message.status = DeliveryStatus.SENT
        message.sent_at = now
        message.error = None
    else:
        message.error = result.error
        if message.attempts >= MAX_ATTEMPTS:
            message.status = DeliveryStatus.FAILED
        else:
            message.send_after = now + RETRY_AFTER
    await session.commit()
    return True


async def check_whatsapp_session(
    session: AsyncSession, now: datetime | None = None, notifier: Notifier | None = None
) -> str:
    """The worker's session check (every 5 minutes); see `_record_session_status`."""
    now = now or utcnow()
    status = (await (notifier or get_notifier()).session_info()).status
    await _record_session_status(session, status, now)
    return status


async def _record_session_status(session: AsyncSession, status: str, now: datetime) -> None:
    """Remember the status, and put one entry in the bell when the WhatsApp connection drops
    (and one when it is back)."""
    settings = await repository.settings(session)
    before = settings.whatsapp_status
    settings.whatsapp_status = status[:30]
    settings.whatsapp_checked_at = now
    await session.commit()
    if not settings.whatsapp_enabled:
        return
    if status != READY and before in (None, READY):
        await add_feed_entry(
            session,
            kind=NotificationKind.SYSTEM,
            template="whatsapp_disconnected",
            subject="WhatsApp alerts are not going out",
            message=(
                f"The WhatsApp connection is '{status}'. Alerts still reach this bell. "
                "An admin should reconnect WhatsApp in Settings → Notifications."
            ),
        )
    elif status == READY and before not in (None, READY):
        await add_feed_entry(
            session,
            kind=NotificationKind.SYSTEM,
            template="whatsapp_connected",
            subject="WhatsApp alerts are back",
            message="The WhatsApp connection is ready again.",
        )
