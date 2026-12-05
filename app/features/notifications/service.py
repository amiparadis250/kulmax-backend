"""Business rules for `notifications`; the only module other features may call.

The staff dashboard feed (the bell), queued client emails, and staff WhatsApp alerts with
reminders (Phase 6a). See docs/specs/notifications.md.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import BusinessRuleError, NotFoundError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.incidents import service as incidents_service
from app.features.incidents.models import IncidentStatus
from app.features.incidents.schemas import IncidentRead
from app.features.notifications import alerts, repository
from app.features.notifications.models import (
    Channel,
    DeliveryStatus,
    Notification,
    NotificationKind,
)
from app.features.notifications.schemas import (
    NotificationSettingsRead,
    NotificationSettingsUpdate,
    WhatsAppStatusRead,
)
from app.features.notifications.whatsapp import READY, Notifier, chat_id, get_notifier
from app.features.users import service as users_service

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
    """Queue an email to a client. Sending (email provider + worker) comes in Phase 6; until then
    the row waits in the log as `queued`."""
    entry = Notification(
        kind=NotificationKind.CLIENT_ORDER,
        template=template,
        channel=Channel.EMAIL,
        recipient_client_id=client_id,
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


async def whatsapp_status(session: AsyncSession) -> WhatsAppStatusRead:
    row = await repository.settings(session)
    await session.commit()
    return WhatsAppStatusRead(
        connected=row.whatsapp_status == READY,
        status=row.whatsapp_status or "unknown",
        checked_at=row.whatsapp_checked_at,
    )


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
    """The worker's session check: remember the status, and put one entry in the bell when the
    WhatsApp connection drops (and one when it is back)."""
    now = now or utcnow()
    settings = await repository.settings(session)
    status = await (notifier or get_notifier()).session_status()
    before = settings.whatsapp_status
    settings.whatsapp_status = status[:30]
    settings.whatsapp_checked_at = now
    await session.commit()
    if not settings.whatsapp_enabled:
        return status
    if status != READY and before in (None, READY):
        await add_feed_entry(
            session,
            kind=NotificationKind.SYSTEM,
            template="whatsapp_disconnected",
            subject="WhatsApp alerts are not going out",
            message=(
                f"The WhatsApp connection is '{status}'. Alerts still reach this bell. "
                "An admin should reconnect WhatsApp (scan the QR code in OpenWA)."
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
    return status
