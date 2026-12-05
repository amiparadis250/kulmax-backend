"""SQLAlchemy models owned by `api_keys`. See docs/specs/api_keys.md."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class ApiKeyMode(StrEnum):
    TEST = "test"
    LIVE = "live"


class ApiKey(EntityMixin, Base):
    __tablename__ = "api_keys"

    name: Mapped[str] = mapped_column(String(80))
    mode: Mapped[ApiKeyMode] = mapped_column(
        Enum(
            ApiKeyMode,
            name="api_key_mode",
            native_enum=False,
            create_constraint=True,
            length=10,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    # The first characters of the key, shown in lists so people can tell keys apart.
    prefix: Mapped[str] = mapped_column(String(16))
    # SHA-256 of the key; the key itself is never stored.
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
