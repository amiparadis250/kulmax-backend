"""Business rules for `readings`; the public interface of the feature. See docs/specs/readings.md.

Ingest: authenticate the device → parse with the gateway adapter → store new readings (gateway
retries are ignored) → store positions (`tracking`) → move the sensor's "last seen" (`sensors`) →
commit → publish `reading.recorded` per new reading, oldest first (`incidents` evaluates them).
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.errors import AuthenticationError, BusinessRuleError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.readings import repository
from app.features.readings.adapters import KulmaxV1Payload, ReadingIn, parse_kulmax_v1
from app.features.readings.events import READING_RECORDED, ReadingRecorded
from app.features.readings.models import Reading
from app.features.readings.schemas import (
    IngestResult,
    LatestReadingRead,
    ReadingRead,
    RejectedReading,
)
from app.features.sensors import service as sensors_service
from app.features.tracking import service as tracking_service
from app.features.vehicles import service as vehicles_service
from app.features.vehicles.models import VehicleType
from app.features.vehicles.schemas import normalize_plate

logger = logging.getLogger(__name__)
FUTURE_TOLERANCE = timedelta(minutes=5)


async def ingest(
    session: AsyncSession, payload: KulmaxV1Payload, header_token: str | None
) -> IngestResult:
    device = await sensors_service.authenticate_device(
        session, header_token or payload.device_token
    )
    parsed = parse_kulmax_v1(payload)
    if parsed.device_id != device.device_id:
        raise AuthenticationError(
            "This token belongs to another device", code="invalid_device_token"
        )
    await _warn_on_plate_mismatch(
        session, device.vehicle_id, parsed.vehicle_plate, device.device_id
    )

    now = utcnow()
    rejected = [RejectedReading(index=i, reason=r) for i, r in parsed.rejected]
    valid: list[ReadingIn] = []
    for index, item in parsed.readings:
        if item.measured_at > now + FUTURE_TOLERANCE:
            rejected.append(RejectedReading(index=index, reason="measured_at: in the future"))
        else:
            valid.append(item)
    valid.sort(key=lambda r: r.measured_at)

    new: list[tuple[uuid.UUID, ReadingIn]] = []
    for item in valid:
        reading_id = await repository.insert_new(
            session,
            {
                "sensor_id": device.sensor_id,
                "vehicle_id": device.vehicle_id,
                "temperature_c": Decimal(str(item.temperature_c)),
                "measured_at": item.measured_at,
                "received_at": now,
                "humidity_pct": item.humidity_pct,
                "door_open": item.door_open,
                "cooling_on": item.cooling_on,
                "battery_pct": item.battery_pct,
                "power_source": item.power_source,
                "signal_dbm": item.signal_dbm,
            },
        )
        if reading_id is not None:
            new.append((reading_id, item))

    points = [r.position for r in valid if r.position is not None]
    positions = await tracking_service.record_positions(
        session, device.sensor_id, device.vehicle_id, points
    )
    back_online = None
    if valid:
        newest = valid[-1]
        back_online = await sensors_service.mark_seen(
            session,
            device.sensor_id,
            sensors_service.SeenUpdate(
                newest_measured_at=newest.measured_at,
                newest_position_at=max((p.measured_at for p in points), default=None),
                firmware=parsed.firmware,
                battery_pct=newest.battery_pct,
                signal_dbm=newest.signal_dbm,
                power_source=newest.power_source,
            ),
        )
    await session.commit()

    await sensors_service.publish_back_online(back_online)
    for reading_id, item in new:
        await events.publish(
            READING_RECORDED,
            ReadingRecorded(
                reading_id=reading_id,
                sensor_id=device.sensor_id,
                vehicle_id=device.vehicle_id,
                temperature_c=item.temperature_c,
                measured_at=item.measured_at,
            ),
        )
    return IngestResult(
        accepted=len(new),
        duplicates=len(valid) - len(new),
        rejected=sorted(rejected, key=lambda r: r.index),
        positions=positions,
    )


async def _warn_on_plate_mismatch(
    session: AsyncSession, vehicle_id: uuid.UUID | None, sent: str | None, device_id: str
) -> None:
    """The truck comes from the sensor registry; the plate in the payload is only checked."""
    if not sent or vehicle_id is None:
        return
    registered = (await vehicles_service.plates_by_ids(session, {vehicle_id})).get(vehicle_id)
    try:
        sent_plate = normalize_plate(sent)
    except ValueError:
        sent_plate = sent
    if registered and sent_plate != registered:
        logger.warning(
            "Device %s sent plate %r but is registered on %s; using the registry",
            device_id,
            sent,
            registered,
        )


# --- reading -----------------------------------------------------------------------------------


def to_read(r: Reading) -> ReadingRead:
    return ReadingRead(
        id=r.id,
        sensor_id=r.sensor_id,
        vehicle_id=r.vehicle_id,
        temperature_c=float(r.temperature_c),
        measured_at=r.measured_at,
        received_at=r.received_at,
        humidity_pct=r.humidity_pct,
        door_open=r.door_open,
        cooling_on=r.cooling_on,
        battery_pct=r.battery_pct,
        power_source=r.power_source,
        signal_dbm=r.signal_dbm,
    )


async def list_readings(
    session: AsyncSession,
    params: PageParams,
    *,
    vehicle_id: uuid.UUID | None,
    sensor_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
) -> tuple[Sequence[Reading], int]:
    if vehicle_id is None and sensor_id is None:
        raise BusinessRuleError(
            "Choose a truck or a sensor",
            code="validation_error",
            details={"fields": {"vehicle_id": "vehicle_id or sensor_id is required"}},
        )
    return await repository.list_readings(
        session,
        vehicle_id=vehicle_id,
        sensor_id=sensor_id,
        start=start,
        end=end,
        offset=params.offset,
        limit=params.limit,
    )


async def previous_reading(
    session: AsyncSession, sensor_id: uuid.UUID, before: datetime
) -> Reading | None:
    """The sensor's reading just before `before` (the incidents blip filter)."""
    return await repository.previous(session, sensor_id, before)


async def readings_between(
    session: AsyncSession, vehicle_id: uuid.UUID, start: datetime, end: datetime
) -> list[ReadingRead]:
    rows, _ = await repository.list_readings(
        session, vehicle_id=vehicle_id, sensor_id=None, start=start, end=end, offset=0, limit=2000
    )
    return [to_read(r) for r in rows]


async def latest(session: AsyncSession) -> list[LatestReadingRead]:
    """Each active cold-chain truck with its newest reading and position (the fleet view)."""
    trucks, _ = await vehicles_service.list_vehicles(
        session, PageParams(page=1, limit=100), vehicle_type=VehicleType.COLD_CHAIN, is_active=True
    )
    ids = [t.id for t in trucks]
    readings = await repository.latest_for_vehicles(session, ids)
    out: list[LatestReadingRead] = []
    for truck in trucks:
        reading = readings.get(truck.id)
        sensor = await sensors_service.sensor_of_vehicle(session, truck.id)
        position = await tracking_service.latest_position(session, truck.id)
        out.append(
            LatestReadingRead(
                vehicle_id=truck.id,
                plate=truck.plate,
                in_service=truck.in_service,
                sensor_id=sensor.id if sensor else None,
                temperature_c=float(reading.temperature_c) if reading else None,
                measured_at=reading.measured_at if reading else None,
                humidity_pct=reading.humidity_pct if reading else None,
                door_open=reading.door_open if reading else None,
                cooling_on=reading.cooling_on if reading else None,
                battery_pct=reading.battery_pct if reading else None,
                power_source=reading.power_source if reading else None,
                signal_dbm=reading.signal_dbm if reading else None,
                lat=position.lat if position else None,
                lng=position.lng if position else None,
                speed_kmh=position.speed_kmh if position else None,
                heading_deg=position.heading_deg if position else None,
                position_at=position.measured_at if position else None,
            )
        )
    return out


async def temperature_buckets(
    session: AsyncSession,
    vehicle_id: uuid.UUID,
    *,
    start: datetime,
    end: datetime,
    size: timedelta | None,
    origin: datetime,
    limit: int = 20_000,
) -> list[tuple[datetime, float, float, float, int]]:
    """Min / avg / max / count of the truck's readings per bucket (reports.md); avg to 0.1 °C."""
    rows = await repository.temperature_buckets(
        session,
        vehicle_id=vehicle_id,
        start=start,
        end=end,
        size=size,
        origin=origin,
        limit=limit,
    )
    return [
        (at, float(low), round(float(mean), 1), float(high), int(count))
        for at, low, mean, high, count in rows
    ]
