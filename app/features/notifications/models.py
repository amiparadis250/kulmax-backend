"""SQLAlchemy models owned by `notifications`. See docs/specs/notifications.md.

One table is both the notification log and the queue: staff dashboard feed rows
(`channel = dashboard`), queued client emails, and staff WhatsApp alerts (Phase 6a).
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class NotificationKind(StrEnum):
    ALERT = "alert"
    REMINDER = "reminder"
    SYSTEM = "system"
    CLIENT_ACCOUNT = "client_account"
    CLIENT_ORDER = "client_order"
    STAFF_ORDER = "staff_order"


class Channel(StrEnum):
    WHATSAPP = "whatsapp"
    EMAIL = "email"
    DASHBOARD = "dashboard"


class DeliveryStatus(StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"


def _str_enum(enum: type[StrEnum], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class Notification(EntityMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_channel_created_at", "channel", "created_at"),
        Index("ix_notifications_order_id", "order_id"),
    )

    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id"), index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    group_key: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[NotificationKind] = mapped_column(_str_enum(NotificationKind, "notification_kind"))
    template: Mapped[str] = mapped_column(String(50))
    channel: Mapped[Channel] = mapped_column(_str_enum(Channel, "notification_channel"))
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    recipient_client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    recipient_contact_id: Mapped[uuid.UUID | None] = mapped_column()
    recipient_address: Mapped[str | None] = mapped_column(String(254))
    subject: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[DeliveryStatus] = mapped_column(
        _str_enum(DeliveryStatus, "delivery_status"), default=DeliveryStatus.QUEUED
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    send_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationSettings(EntityMixin, Base):
    """Alert settings (one row, admin-managed) and the last WhatsApp session status seen."""

    __tablename__ = "notification_settings"
    __table_args__ = (
        CheckConstraint(
            "reminder_interval_minutes BETWEEN 5 AND 240", name="reminder_interval_range"
        ),
        CheckConstraint("max_whatsapp_reminders BETWEEN 0 AND 10", name="max_reminders_range"),
    )

    reminder_interval_minutes: Mapped[int] = mapped_column(
        SmallInteger, default=15, server_default="15"
    )
    max_whatsapp_reminders: Mapped[int] = mapped_column(SmallInteger, default=3, server_default="3")
    whatsapp_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    email_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    whatsapp_status: Mapped[str | None] = mapped_column(String(30))
    whatsapp_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
