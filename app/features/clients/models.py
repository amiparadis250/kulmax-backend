import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin


class ClientType(StrEnum):
    INDIVIDUAL = "individual"
    BUSINESS = "business"


class BusinessCategory(StrEnum):
    """What a business client does (business accounts only)."""

    AGRICULTURE = "agriculture"
    HOSPITALITY = "hospitality"
    FOOD_BEVERAGE = "food_beverage"
    RETAIL = "retail"
    OTHER = "other"


class TransportNeeded(StrEnum):
    """The kind of transport the client mainly needs (asked at signup)."""

    REFRIGERATED = "refrigerated"
    FRESH_PRODUCE = "fresh_produce"
    FOOD_DELIVERY = "food_delivery"
    PARCEL_DELIVERY = "parcel_delivery"
    OTHER = "other"


class ActionPurpose(StrEnum):
    VERIFY_EMAIL = "verify_email"
    RESET_PASSWORD = "reset_password"  # noqa: S105 - purpose name, not a secret


def _str_enum(enum: type[StrEnum], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class Client(EntityMixin, Base):
    __tablename__ = "clients"
    __table_args__ = (
        CheckConstraint(
            "(type = 'business' AND company_name IS NOT NULL)"
            " OR (type = 'individual' AND company_name IS NULL)",
            name="company_name_matches_type",
        ),
        CheckConstraint(
            "type = 'business' OR (business_category IS NULL AND tin_number IS NULL)",
            name="business_fields_only_for_business",
        ),
    )

    type: Mapped[ClientType] = mapped_column(_str_enum(ClientType, "client_type"))
    full_name: Mapped[str] = mapped_column(String(255))
    company_name: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(30))
    # Stored lower-cased by the service.
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    business_category: Mapped[BusinessCategory | None] = mapped_column(
        _str_enum(BusinessCategory, "business_category")
    )
    # Rwanda Revenue Authority TIN, 9 digits (business accounts only).
    tin_number: Mapped[str | None] = mapped_column(String(9))
    transport_needed: Mapped[TransportNeeded | None] = mapped_column(
        _str_enum(TransportNeeded, "transport_needed")
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None


class ClientRefreshToken(EntityMixin, Base):
    __tablename__ = "client_refresh_tokens"

    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClientActionToken(EntityMixin, Base):
    __tablename__ = "client_action_tokens"

    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[ActionPurpose] = mapped_column(_str_enum(ActionPurpose, "action_purpose"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    new_email: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
