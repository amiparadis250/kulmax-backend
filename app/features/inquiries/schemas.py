import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.features.inquiries.models import InquiryStatus


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


_Clean = AfterValidator(_strip_or_none)
Text60 = Annotated[str | None, Field(max_length=60), _Clean]
Text100 = Annotated[str | None, Field(max_length=100), _Clean]
Text200 = Annotated[str | None, Field(max_length=200), _Clean]
Text500 = Annotated[str | None, Field(max_length=500), _Clean]
Text5000 = Annotated[str | None, Field(max_length=5000), _Clean]


class InquiryIn(BaseModel):
    """The website contact form. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    email: EmailStr
    company: Text200 = None
    phone: Text60 = None
    service: Text200 = None
    commodity: Text500 = None
    origin: Text500 = None
    destination: Text500 = None
    temperature_range: Text100 = None
    volume: Text200 = None
    timeline: Text100 = None
    message: Text5000 = None


class InquiryReceivedOut(BaseModel):
    message: str


class InquiryOpsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: str
    company: str | None
    phone: str | None
    service: str | None
    commodity: str | None
    origin: str | None
    destination: str | None
    temperature_range: str | None
    volume: str | None
    timeline: str | None
    message: str | None
    status: InquiryStatus
    handled_by: uuid.UUID | None
    handled_by_name: str | None = None
    handled_at: datetime | None
    created_at: datetime
    updated_at: datetime
