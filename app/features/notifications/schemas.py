"""Pydantic request/response models for `notifications`. See docs/specs/notifications.md."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.features.notifications.models import Channel, DeliveryStatus, NotificationKind


class DashboardNotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: NotificationKind
    template: str
    subject: str | None
    message: str
    order_id: uuid.UUID | None
    incident_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime


class NotificationSettingsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reminder_interval_minutes: int
    max_whatsapp_reminders: int
    whatsapp_enabled: bool
    email_enabled: bool


class NotificationSettingsUpdate(BaseModel):
    """Only the fields sent change."""

    model_config = ConfigDict(extra="forbid")

    reminder_interval_minutes: Annotated[int, Field(ge=5, le=240)] | None = None
    max_whatsapp_reminders: Annotated[int, Field(ge=0, le=10)] | None = None
    whatsapp_enabled: bool | None = None
    email_enabled: bool | None = None


class WhatsAppStatusRead(BaseModel):
    """The alert number, asked live from OpenWA. `connected` = the session is `ready`; `status` is
    OpenWA's (or `not_created`, `unreachable`, `error_<http status>`); `phone` (digits) and `name`
    once a phone is linked; `error` = OpenWA's reason when it failed; `backend` = `fake` when
    nothing is really sent (development)."""

    connected: bool
    status: str
    phone: str | None = None
    name: str | None = None
    error: str | None = None
    backend: Literal["openwa", "fake"]
    checked_at: datetime | None


class WhatsAppQrRead(BaseModel):
    """`qr_code` = a PNG data URL to show and scan, or null while there is none (starting, or
    linked already)."""

    qr_code: str | None
    status: str


class WhatsAppTestSend(BaseModel):
    """A test WhatsApp message (admin). `phone` defaults to the admin's own phone; `text` to a
    standard test line."""

    model_config = ConfigDict(extra="forbid")

    phone: Annotated[str, Field(min_length=9, max_length=30)] | None = None
    text: Annotated[str, Field(min_length=1, max_length=1000)] | None = None


class EmailStatusRead(BaseModel):
    """How email is sent (Settings → Notifications). The password is never returned."""

    backend: Literal["smtp", "fake"]
    from_address: str | None
    from_name: str
    smtp_host: str | None


class EmailTestSend(BaseModel):
    """Optional body of `POST /notifications/email/test`: without `to`, it goes to your own
    email address."""

    model_config = ConfigDict(extra="forbid")

    to: EmailStr | None = None


class NotificationLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: NotificationKind
    template: str
    channel: Channel
    recipient_address: str | None
    subject: str | None
    message: str
    status: DeliveryStatus
    attempts: int
    error: str | None
    incident_id: uuid.UUID | None
    order_id: uuid.UUID | None
    sent_at: datetime | None
    created_at: datetime
