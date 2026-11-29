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

from app.features.clients.models import ClientType

_E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")


def normalize_phone(value: str) -> str:
    """Accept E.164 or a Rwandan local number; return E.164 (`+250788123456`)."""
    cleaned = re.sub(r"[\s\-().]", "", value)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif re.fullmatch(r"07[0-9]{8}", cleaned):  # local Rwandan mobile, e.g. 0788123456
        cleaned = "+250" + cleaned[1:]
    elif re.fullmatch(r"2507[0-9]{8}", cleaned):
        cleaned = "+" + cleaned
    if not _E164.fullmatch(cleaned):
        raise ValueError("Phone must be in international format, e.g. +250788123456")
    return cleaned


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


Phone = Annotated[str, AfterValidator(normalize_phone)]
Password = Annotated[str, Field(min_length=8, max_length=128)]
FullName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
CompanyName = Annotated[str | None, Field(max_length=255), AfterValidator(_strip_or_none)]
Address = Annotated[str | None, Field(max_length=1000), AfterValidator(_strip_or_none)]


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

    @model_validator(mode="after")
    def _company_matches_type(self) -> Self:
        if self.type == ClientType.BUSINESS and not self.company_name:
            raise ValueError("company_name is required for a business account")
        if self.type == ClientType.INDIVIDUAL and self.company_name:
            raise ValueError("company_name must be empty for an individual account")
        return self


class TokenIn(_In):
    token: str = Field(min_length=1, max_length=200)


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
    email_verified: bool
    created_at: datetime


class ProfileUpdateIn(_In):
    """Only the fields sent are changed. `company_name: null` / `address: null` clear them."""

    type: ClientType | None = None
    full_name: FullName | None = None
    company_name: CompanyName = None
    phone: Phone | None = None
    address: Address = None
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
    email_verified: bool
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
