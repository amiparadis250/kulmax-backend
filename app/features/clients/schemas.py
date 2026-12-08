import re
import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.core.phone import Phone
from app.features.clients.models import BusinessCategory, ClientType, TransportNeeded
from app.features.orders.schemas import OrderOpsListOut

_TIN = re.compile(r"^[0-9]{9}$")


def normalize_tin(value: str | None) -> str | None:
    """Rwandan TIN: 9 digits; spaces and dashes are ignored. Empty → None."""
    if value is None:
        return None
    cleaned = re.sub(r"[\s\-]", "", value)
    if not cleaned:
        return None
    if not _TIN.fullmatch(cleaned):
        raise ValueError("TIN must be 9 digits, e.g. 102345678")
    return cleaned


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


Password = Annotated[str, Field(min_length=8, max_length=128)]
FullName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
CompanyName = Annotated[str | None, Field(max_length=255), AfterValidator(_strip_or_none)]
Address = Annotated[str | None, Field(max_length=1000), AfterValidator(_strip_or_none)]
Tin = Annotated[str | None, Field(max_length=30), AfterValidator(normalize_tin)]

_BUSINESS_ONLY = ("company_name", "business_category", "tin_number")


class _In(BaseModel):
    """Client request bodies reject unknown fields (ADR 0006)."""

    model_config = ConfigDict(extra="forbid")


# --- client portal: auth -------------------------------------------------------------------


class SignupIn(_In):
    type: ClientType
    full_name: FullName
    company_name: CompanyName = None
    phone: Phone
    email: EmailStr
    password: Password
    address: Address = None
    business_category: BusinessCategory | None = None
    tin_number: Tin = None
    transport_needed: TransportNeeded | None = None

    @model_validator(mode="after")
    def _company_matches_type(self) -> Self:
        if self.type == ClientType.BUSINESS and not self.company_name:
            raise ValueError("company_name is required for a business account")
        if self.type == ClientType.INDIVIDUAL:
            for name in _BUSINESS_ONLY:
                if getattr(self, name):
                    raise ValueError(f"{name} must be empty for an individual account")
        return self


class TokenIn(_In):
    token: str = Field(min_length=1, max_length=200)


class VerifyCodeIn(_In):
    code: str = Field(pattern=r"^\s*\d{6}\s*$", description="The 6-digit code from the email")


class LoginIn(_In):
    # Plain str so a malformed email gets the same 401 as a wrong password.
    email: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(_In):
    refresh_token: str = Field(min_length=1, max_length=200)


class ForgotPasswordIn(_In):
    email: str = Field(min_length=1, max_length=255)


class ResetPasswordIn(_In):
    token: str = Field(min_length=1, max_length=200)
    new_password: Password


class MessageOut(BaseModel):
    message: str


class ClientTokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token type
    expires_in: int = Field(description="Access token lifetime in seconds")


# --- client portal: profile ----------------------------------------------------------------


class ClientMeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: ClientType
    full_name: str
    company_name: str | None
    phone: str
    email: str
    address: str | None
    business_category: BusinessCategory | None
    tin_number: str | None
    transport_needed: TransportNeeded | None
    email_verified: bool
    created_at: datetime


class ProfileUpdateIn(_In):
    """Only the fields sent are changed. `null` clears an optional field. Switching to
    `individual` clears company_name, business_category and tin_number."""

    type: ClientType | None = None
    full_name: FullName | None = None
    company_name: CompanyName = None
    phone: Phone | None = None
    address: Address = None
    business_category: BusinessCategory | None = None
    tin_number: Tin = None
    transport_needed: TransportNeeded | None = None
    new_password: Password | None = None
    current_password: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name in ("type", "full_name", "phone", "new_password"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if self.new_password is not None and not self.current_password:
            raise ValueError("current_password is required to set a new password")
        return self


class ChangeEmailIn(_In):
    new_email: EmailStr
    current_password: str = Field(min_length=1, max_length=128)


# --- operations ----------------------------------------------------------------------------


class ClientOpsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: ClientType
    full_name: str
    company_name: str | None
    phone: str
    email: str
    address: str | None
    business_category: BusinessCategory | None
    tin_number: str | None
    transport_needed: TransportNeeded | None
    email_verified: bool
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ClientMoney(BaseModel):
    """Money across a client's orders (orders.md, clients extras). `paid_rwf` from Phase 3."""

    ordered_rwf: float
    paid_rwf: float
    owed_rwf: float
    open_rwf: float


class ClientListOpsOut(ClientOpsOut):
    orders_count: int
    owed_rwf: float


class ClientDetailOpsOut(ClientOpsOut):
    order_counts: dict[str, int]
    recent_orders: list[OrderOpsListOut]
    totals: ClientMoney
