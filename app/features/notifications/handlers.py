"""Event handlers of `notifications` (registered on import, see the package `__init__`).

Staff dashboard feed entries for what clients do on the portal, client emails (account emails go
out at once; order emails through the worker's queue), and staff WhatsApp alerts for incidents
(Phase 6a).
"""

import uuid

from app.core import events
from app.core.config import get_settings
from app.core.db import handler_session
from app.features.clients import service as clients_service
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
    PasswordResetRequested,
    SignupExistingEmail,
    VerificationRequested,
)
from app.features.incidents.events import (
    INCIDENT_RECOVERED,
    INCIDENTS_OPENED,
    IncidentRecovered,
    IncidentsOpened,
)
from app.features.notifications import dev_email, service
from app.features.notifications.models import NotificationKind
from app.features.order_messages.events import ORDER_MESSAGE_CREATED, OrderMessageCreated
from app.features.orders import service as orders_service
from app.features.orders.events import (
    ORDER_CREATED,
    ORDER_STATUS_CHANGED,
    OrderCreated,
    OrderStatusChanged,
)
from app.features.sales.events import SALE_RECORDED, SaleRecorded

SIGN_OFF = "\n\nKulmax"


async def _email_now(
    *,
    kind: NotificationKind,
    template: str,
    address: str,
    subject: str,
    message: str,
    client_id: uuid.UUID,
) -> None:
    """Sensitive emails someone is waiting for (links): logged, sent at once, and retried by the
    worker if the mail server fails."""
    async with handler_session() as session:
        entry = await service.queue_email(
            session,
            kind=kind,
            template=template,
            address=address,
            subject=subject,
            message=message,
            sensitive=True,
            recipient_client_id=client_id,
        )
        await service.send_email(session, entry)


def _portal(path: str) -> str:
    return f"{get_settings().client_portal_url.rstrip('/')}{path}"


@events.subscribe(VERIFICATION_REQUESTED)
async def on_verification(event: VerificationRequested) -> None:
    if event.code is not None:
        subject = f"{event.code} is your Kulmax confirmation code"
        message = (
            f"Dear {event.full_name},\n\n"
            f"Use this code to confirm your email ({event.code}).\n\n"
            "It works for 15 minutes."
            f"{SIGN_OFF}"
        )
    else:
        link = _portal(f"/verify-email?token={event.token}")
        subject = "Confirm your new email for Kulmax"
        message = (
            f"Dear {event.full_name},\n\n"
            "Please confirm your new email address with this link (it works for 48 hours):\n\n"
            f"{link}\n\n"
            "If you did not ask for this, you can ignore this email."
            f"{SIGN_OFF}"
        )
    await _email_now(
        kind=NotificationKind.CLIENT_ACCOUNT,
        template="verify_email",
        address=event.email,
        subject=subject,
        message=message,
        client_id=event.client_id,
    )


@events.subscribe(PASSWORD_RESET_REQUESTED)
async def on_password_reset(event: PasswordResetRequested) -> None:
    link = _portal(f"/reset-password?token={event.token}")
    await _email_now(
        kind=NotificationKind.CLIENT_ACCOUNT,
        template="password_reset",
        address=event.email,
        subject="Reset your Kulmax password",
        message=(
            f"Dear {event.full_name},\n\n"
            "To choose a new password, use this link (it works for 1 hour):\n\n"
            f"{link}\n\n"
            "If you did not ask for this, ignore this email: your password stays the same."
            f"{SIGN_OFF}"
        ),
        client_id=event.client_id,
    )


@events.subscribe(SIGNUP_EXISTING_EMAIL)
async def on_signup_existing(event: SignupExistingEmail) -> None:
    await _email_now(
        kind=NotificationKind.CLIENT_ACCOUNT,
        template="account_exists",
        address=event.email,
        subject="You already have a Kulmax account",
        message=(
            f"Dear {event.full_name},\n\n"
            "Someone tried to sign up with this email, but you already have an account. "
            "Sign in, or reset your password there if you forgot it.\n\n"
            f"{_portal('/login')}"
            f"{SIGN_OFF}"
        ),
        client_id=event.client_id,
    )


def _who(company: str | None, contact: str) -> str:
    return company or contact


@events.subscribe(ORDER_CREATED)
async def on_order_created(event: OrderCreated) -> None:
    if event.actor_type != "client":
        return  # staff know about the orders they create themselves
    async with handler_session() as session:
        await service.add_feed_entry(
            session,
            kind=NotificationKind.STAFF_ORDER,
            template="client_new_order",
            subject="New shipment request",
            message=f"{_who(event.company_name, event.contact_name)} sent {event.reference}.",
            order_id=event.order_id,
        )


@events.subscribe(ORDER_STATUS_CHANGED)
async def on_status_changed(event: OrderStatusChanged) -> None:
    if event.actor_type != "client" or event.new_status != "cancelled":
        return
    reason = f" Reason: {event.reason}" if event.reason else ""
    who = _who(event.company_name, event.contact_name)
    async with handler_session() as session:
        await service.add_feed_entry(
            session,
            kind=NotificationKind.STAFF_ORDER,
            template="client_cancelled_order",
            subject="Order cancelled by the client",
            message=f"{who} cancelled {event.reference}.{reason}",
            order_id=event.order_id,
        )


@events.subscribe(ORDER_MESSAGE_CREATED)
async def on_message(event: OrderMessageCreated) -> None:
    if event.sender_type != "client":
        return  # staff messages reach the client by email (Phase 6)
    async with handler_session() as session:
        await service.add_feed_entry(
            session,
            kind=NotificationKind.STAFF_ORDER,
            template="client_message",
            subject="New message",
            message=f"{event.sender_name} wrote about {event.reference}.",
            order_id=event.order_id,
        )


def _rwf(value: float) -> str:
    return f"RWF {round(value):,}"


@events.subscribe(SALE_RECORDED)
async def on_sale_recorded(event: SaleRecorded) -> None:
    """Payment received: email the client (owner decision 2026-12-02)."""
    if event.order_id is None or event.client_id is None:
        return  # one-off sale, or an order without a client account
    async with handler_session() as session:
        order = await orders_service.get_order(session, event.order_id)
        client = await clients_service.get_order_profile(session, event.client_id)
        pay = orders_service.payment_of(order)
        balance = pay.balance_rwf or 0
        left = (
            f"Balance still due: {_rwf(balance)}." if balance > 0 else "Your order is fully paid."
        )
        subject = f"Payment received for {order.reference}"
        message = (
            f"Dear {client.contact_name},\n\n"
            f"We received {_rwf(event.amount)} on {event.sale_date:%d %b %Y} "
            f"for {order.reference}. "
            f"{left}{SIGN_OFF}"
        )
        await service.queue_client_email(
            session,
            client_id=event.client_id,
            address=client.email,
            template="payment_received",
            subject=subject,
            message=message,
            order_id=order.id,
        )
        dev_email.show(client.email, subject, message)


@events.subscribe(INCIDENTS_OPENED)
async def on_incidents_opened(event: IncidentsOpened) -> None:
    async with handler_session() as session:
        await service.alert_opened(
            session, [item.incident_id for item in event.items], event.grouped
        )


@events.subscribe(INCIDENT_RECOVERED)
async def on_incident_recovered(event: IncidentRecovered) -> None:
    async with handler_session() as session:
        await service.alert_recovered(session, event.incident_id)
