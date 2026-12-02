"""Pydantic request/response models for `vehicles`. See docs/specs/vehicles.md."""

import re
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict

from app.features.vehicles.models import VehicleType


def normalize_plate(value: str) -> str:
    plate = re.sub(r"[\s\-]", "", value).upper()
    if not re.fullmatch(r"[A-Z0-9]{3,10}", plate):
        raise ValueError("Letters and digits only, e.g. RAE 451 B")
    return plate


Plate = Annotated[str, AfterValidator(normalize_plate)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VehicleCreate(_In):
    plate: Plate
    type: VehicleType
    in_service: bool = True


class VehicleUpdate(_In):
    """Only the fields sent change."""

    plate: Plate | None = None
    type: VehicleType | None = None
    in_service: bool | None = None
    is_active: bool | None = None


class InServiceIn(_In):
    in_service: bool


class VehicleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plate: str
    type: VehicleType
    in_service: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime
