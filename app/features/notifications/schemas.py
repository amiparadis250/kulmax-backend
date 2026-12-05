"""Pydantic request/response models for `notifications`. See docs/specs/notifications.md."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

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
    """`connected` = the OpenWA session is `ready`; `status` = what the worker last saw."""

    connected: bool
    status: str
    checked_at: datetime | None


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
