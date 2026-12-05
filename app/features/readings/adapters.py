"""Gateway payload adapters: one gateway format → internal `ReadingIn` / `PositionIn` items.

Supporting a new gateway format means adding one adapter here and nothing else.

`kulmax_v1` is the confirmed format (owner, 2026-12-02):

    {"device_id": "THS-00017", "vehicle_plate": "RAE 451 B", "firmware": "1.4.2",
     "readings": [{"measured_at": "2026-11-29T13:00:00Z", "temp_c": 4.2, "humidity_pct": 70,
                   "door_open": false, "cooling_on": true,
                   "location": {"lat": -1.9441, "lng": 30.0619, "speed_kmh": 48},
                   "battery_pct": 88, "power_source": "vehicle", "signal_dbm": -77}]}

Each reading is validated on its own, so one bad reading is reported and the rest still count.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.features.tracking.service import PositionIn

MAX_BATCH = 500


@dataclass(frozen=True)
class ReadingIn:
    measured_at: datetime
    temperature_c: float
    humidity_pct: int | None = None
    door_open: bool | None = None
    cooling_on: bool | None = None
    battery_pct: int | None = None
    power_source: str | None = None
    signal_dbm: int | None = None
    position: PositionIn | None = None


@dataclass
class Parsed:
    device_id: str
    vehicle_plate: str
    firmware: str | None
    readings: list[tuple[int, ReadingIn]] = field(default_factory=list)  # (index in payload, item)
    rejected: list[tuple[int, str]] = field(default_factory=list)


# --- kulmax_v1 -----------------------------------------------------------------------------------


class _Location(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lat: Annotated[float, Field(ge=-90, le=90)]
    lng: Annotated[float, Field(ge=-180, le=180)]
    speed_kmh: Annotated[float, Field(ge=0, le=250)] | None = None


class _ReadingV1(BaseModel):
    """Unknown fields are ignored so a firmware update that adds a field keeps working."""

    model_config = ConfigDict(extra="ignore")

    measured_at: AwareDatetime
    temp_c: Annotated[float, Field(ge=-60, le=80)]
    humidity_pct: Annotated[int, Field(ge=0, le=100)] | None = None
    door_open: bool | None = None
    cooling_on: bool | None = None
    location: dict[str, Any] | None = None
    battery_pct: Annotated[int, Field(ge=0, le=100)] | None = None
    power_source: Annotated[str, StringConstraints(max_length=20)] | None = None
    signal_dbm: Annotated[int, Field(ge=-150, le=0)] | None = None


class KulmaxV1Payload(BaseModel):
    """The request body of `POST /api/v1/ingest/readings` (OpenAPI documents this shape)."""

    model_config = ConfigDict(extra="ignore")

    device_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    # How Kulmax finds the truck (spaces, dashes and case are ignored).
    vehicle_plate: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)
    ]
    firmware: Annotated[str, StringConstraints(max_length=40)] | None = None
    readings: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=MAX_BATCH)]


def _position(raw: dict[str, Any] | None, measured_at: datetime) -> PositionIn | None:
    """No fix → the gateway sends null, leaves it out, or sends 0,0: skip the point only."""
    if not raw:
        return None
    try:
        loc = _Location.model_validate(raw)
    except ValidationError:
        return None
    if loc.lat == 0 and loc.lng == 0:
        return None
    return PositionIn(measured_at=measured_at, lat=loc.lat, lng=loc.lng, speed_kmh=loc.speed_kmh)


def _reason(error: ValidationError) -> str:
    first = error.errors()[0]
    where = ".".join(str(p) for p in first.get("loc", ())) or "reading"
    return f"{where}: {first.get('msg', 'invalid')}"


def parse_kulmax_v1(payload: KulmaxV1Payload) -> Parsed:
    parsed = Parsed(
        device_id=payload.device_id, vehicle_plate=payload.vehicle_plate, firmware=payload.firmware
    )
    for index, raw in enumerate(payload.readings):
        try:
            item = _ReadingV1.model_validate(raw)
        except ValidationError as exc:
            parsed.rejected.append((index, _reason(exc)))
            continue
        parsed.readings.append(
            (
                index,
                ReadingIn(
                    measured_at=item.measured_at,
                    temperature_c=item.temp_c,
                    humidity_pct=item.humidity_pct,
                    door_open=item.door_open,
                    cooling_on=item.cooling_on,
                    battery_pct=item.battery_pct,
                    power_source=item.power_source,
                    signal_dbm=item.signal_dbm,
                    position=_position(item.location, item.measured_at),
                ),
            )
        )
    return parsed
