import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class InquiryStatus(StrEnum):
    NEW = "new"
    HANDLED = "handled"


class Inquiry(EntityMixin, Base):
    """A quotation request from the public website's contact form (docs/specs/inquiries.md)."""

    __tablename__ = "inquiries"
    __table_args__ = (Index("ix_inquiries_status_created_at", "status", "created_at"),)

    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(255))
    company: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(60))
    service: Mapped[str | None] = mapped_column(String(200))
    commodity: Mapped[str | None] = mapped_column(String(500))
    origin: Mapped[str | None] = mapped_column(String(500))
    destination: Mapped[str | None] = mapped_column(String(500))
    temperature_range: Mapped[str | None] = mapped_column(String(100))
    volume: Mapped[str | None] = mapped_column(String(200))
    timeline: Mapped[str | None] = mapped_column(String(100))
    message: Mapped[str | None] = mapped_column(Text)
    status: Mapped[InquiryStatus] = mapped_column(
        Enum(
            InquiryStatus,
            name="inquiry_status",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda members: [m.value for m in members],
        ),
        default=InquiryStatus.NEW,
        server_default=InquiryStatus.NEW.value,
    )
    handled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
