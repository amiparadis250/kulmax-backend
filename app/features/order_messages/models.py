import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class SenderType(StrEnum):
    CLIENT = "client"
    STAFF = "staff"


class OrderMessage(EntityMixin, Base):
    """Never edited or deleted; only the read markers change."""

    __tablename__ = "order_messages"
    __table_args__ = (
        CheckConstraint(
            "(sender_type = 'client'"
            " AND sender_client_id IS NOT NULL AND sender_staff_id IS NULL)"
            " OR (sender_type = 'staff'"
            " AND sender_staff_id IS NOT NULL AND sender_client_id IS NULL)",
            name="sender_matches_type",
        ),
        Index("ix_order_messages_order_id_created_at", "order_id", "created_at"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    sender_type: Mapped[SenderType] = mapped_column(
        Enum(
            SenderType,
            name="sender_type",
            native_enum=False,
            create_constraint=True,
            length=10,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    sender_client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    sender_staff_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    read_by_client_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_by_staff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
