"""Business rules for `sensors`; the only module other features may call.

Device tokens (shown once, stored hashed), the sensor ↔ truck registry, "last seen", and offline
detection (worker job). See docs/specs/sensors.md.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.errors import AuthenticationError, ConflictError, NotFoundError
from app.core.pagination import PageParams
from app.core.security import generate_opaque_token, hash_opaque_token
from app.core.time import utcnow
from app.features.sensors import repository
from app.features.sensors.events import (
    SENSOR_BACK_ONLINE,
    SENSORS_OFFLINE_DETECTED,
    OfflineItem,
    SensorBackOnline,
    SensorsOfflineDetected,
)
from app.features.sensors.models import Sensor, SensorOfflinePeriod
from app.features.sensors.schemas import SensorCreate, SensorRead, SensorUpdate
from app.features.vehicles import service as vehicles_service


def is_online(sensor: Sensor, now: datetime | None = None) -> bool:
    if not sensor.is_active or sensor.last_seen_at is None:
        return False
    now = now or utcnow()
    return now - sensor.last_seen_at < timedelta(minutes=sensor.offline_after_minutes)


def to_read(sensor: Sensor) -> SensorRead:
    return SensorRead(
        id=sensor.id,
        device_id=sensor.device_id,
        vehicle_id=sensor.vehicle_id,
        offline_after_minutes=sensor.offline_after_minutes,
        last_seen_at=sensor.last_seen_at,
        is_active=sensor.is_active,
        online=is_online(sensor),
        token_rotated_at=sensor.token_rotated_at,
        firmware=sensor.firmware,
        last_position_at=sensor.last_position_at,
        battery_pct=sensor.battery_pct,
        signal_dbm=sensor.signal_dbm,
        power_source=sensor.power_source,
        created_at=sensor.created_at,
        updated_at=sensor.updated_at,
    )


async def get_sensor(session: AsyncSession, sensor_id: uuid.UUID) -> Sensor:
    sensor = await repository.get(session, sensor_id)
    if sensor is None:
        raise NotFoundError("Sensor not found")
    return sensor


async def list_sensors(
    session: AsyncSession,
    params: PageParams,
    *,
    vehicle_id: uuid.UUID | None = None,
    is_active: bool | None = None,
) -> tuple[Sequence[Sensor], int]:
    return await repository.list_sensors(
        session,
        offset=params.offset,
        limit=params.limit,
        vehicle_id=vehicle_id,
        is_active=is_active,
    )


async def _check_vehicle_free(
    session: AsyncSession, vehicle_id: uuid.UUID, *, sensor_id: uuid.UUID | None = None
) -> None:
    await vehicles_service.get_vehicle(session, vehicle_id)  # 404 if unknown
    if await repository.active_sensor_of_vehicle(session, vehicle_id, excluding=sensor_id):
        raise ConflictError(
            "This truck already has an active sensor",
            code="vehicle_has_sensor",
            details={"fields": {"vehicle_id": "Unlink the truck's current sensor first"}},
        )


async def create_sensor(session: AsyncSession, data: SensorCreate) -> tuple[Sensor, str]:
    if await repository.get_by_device_id(session, data.device_id):
        raise ConflictError(
            "A sensor with this device id already exists",
            code="device_id_taken",
            details={"fields": {"device_id": "Another sensor already uses this id"}},
        )
    if data.vehicle_id is not None:
        await _check_vehicle_free(session, data.vehicle_id)
    token, token_hash = generate_opaque_token()
    now = utcnow()
    sensor = Sensor(
        device_id=data.device_id,
        vehicle_id=data.vehicle_id,
        offline_after_minutes=data.offline_after_minutes,
        is_active=True,
        token_hash=token_hash,
        token_rotated_at=now,
        monitored_since=now if data.vehicle_id else None,
    )
    session.add(sensor)
    await session.commit()
    return await get_sensor(session, sensor.id), token


async def _close_open_period(
    session: AsyncSession, sensor: Sensor, at: datetime
) -> SensorOfflinePeriod | None:
    period = await repository.open_period(session, sensor.id)
    if period is not None:
        period.ended_at = max(at, period.started_at)
        period.duration_seconds = int((period.ended_at - period.started_at).total_seconds())
    return period


async def update_sensor(session: AsyncSession, sensor_id: uuid.UUID, data: SensorUpdate) -> Sensor:
    sensor = await repository.get(session, sensor_id, lock=True)
    if sensor is None:
        raise NotFoundError("Sensor not found")
    changes = data.model_dump(exclude_unset=True)
    now = utcnow()
    if "vehicle_id" in changes and changes["vehicle_id"] != sensor.vehicle_id:
        if changes["vehicle_id"] is not None:
            await _check_vehicle_free(session, changes["vehicle_id"], sensor_id=sensor.id)
        # Moving a sensor only affects future readings; an open offline period ends here.
        await _close_open_period(session, sensor, now)
        sensor.vehicle_id = changes["vehicle_id"]
        sensor.monitored_since = now if sensor.vehicle_id else None
    if changes.get("offline_after_minutes") is not None:
        sensor.offline_after_minutes = changes["offline_after_minutes"]
    if changes.get("is_active") is not None and changes["is_active"] != sensor.is_active:
        if changes["is_active"] and sensor.vehicle_id:
            await _check_vehicle_free(session, sensor.vehicle_id, sensor_id=sensor.id)
        sensor.is_active = changes["is_active"]
        if not sensor.is_active:
            await _close_open_period(session, sensor, now)
        else:
            sensor.monitored_since = now
    await session.commit()
    return await get_sensor(session, sensor.id)


async def rotate_token(session: AsyncSession, sensor_id: uuid.UUID) -> str:
    sensor = await get_sensor(session, sensor_id)
    token, token_hash = generate_opaque_token()
    sensor.token_hash = token_hash
    sensor.token_rotated_at = utcnow()
    await session.commit()
    return token


# --- ingest ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DeviceContext:
    sensor_id: uuid.UUID
    device_id: str
    vehicle_id: uuid.UUID | None


async def authenticate_device(session: AsyncSession, token: str | None) -> DeviceContext:
    """The sensor a device token belongs to (active sensors only), else 401."""
    sensor = (
        await repository.get_by_token_hash(session, hash_opaque_token(token)) if token else None
    )
    if sensor is None or not sensor.is_active:
        raise AuthenticationError("Invalid device token", code="invalid_device_token")
    return DeviceContext(
        sensor_id=sensor.id, device_id=sensor.device_id, vehicle_id=sensor.vehicle_id
    )


@dataclass(frozen=True)
class SeenUpdate:
    newest_measured_at: datetime
    newest_position_at: datetime | None
    firmware: str | None
    battery_pct: int | None
    signal_dbm: int | None
    power_source: str | None


async def mark_seen(
    session: AsyncSession, sensor_id: uuid.UUID, seen: SeenUpdate
) -> SensorBackOnline | None:
    """After an ingest batch (no commit: `readings` commits). Moves "last seen" forward only and
    closes an open offline period. Returns the back-online event to publish after the commit."""
    sensor = await repository.get(session, sensor_id, lock=True)
    if sensor is None:
        raise NotFoundError("Sensor not found")
    if seen.firmware:
        sensor.firmware = seen.firmware
    if sensor.last_seen_at is None or seen.newest_measured_at > sensor.last_seen_at:
        sensor.last_seen_at = seen.newest_measured_at
        sensor.battery_pct = seen.battery_pct
        sensor.signal_dbm = seen.signal_dbm
        sensor.power_source = seen.power_source
    if seen.newest_position_at and (
        sensor.last_position_at is None or seen.newest_position_at > sensor.last_position_at
    ):
        sensor.last_position_at = seen.newest_position_at
    period = await _close_open_period(session, sensor, seen.newest_measured_at)
    if period is None:
        return None
    return SensorBackOnline(
        sensor_id=sensor.id,
        vehicle_id=period.vehicle_id,
        offline_period_id=period.id,
        ended_at=period.ended_at or seen.newest_measured_at,
    )


async def publish_back_online(event: SensorBackOnline | None) -> None:
    if event is not None:
        await events.publish(SENSOR_BACK_ONLINE, event)


# --- offline detection (worker) -------------------------------------------------------------------


async def detect_offline(
    session: AsyncSession, now: datetime | None = None
) -> SensorsOfflineDetected:
    """Opens an offline period for every monitored sensor silent for `offline_after_minutes`.
    Publishes ONE event listing them all (notifications can group the alert)."""
    now = now or utcnow()
    vehicles = await vehicles_service.monitored_vehicle_ids(session)
    already = await repository.sensors_with_open_period(session)
    items: list[OfflineItem] = []
    for sensor in await repository.monitored_candidates(session, vehicles):
        if sensor.id in already:
            continue
        baseline = sensor.last_seen_at or sensor.monitored_since or sensor.created_at
        if now - baseline <= timedelta(minutes=sensor.offline_after_minutes):
            continue
        period = SensorOfflinePeriod(
            sensor_id=sensor.id,
            vehicle_id=sensor.vehicle_id,
            started_at=baseline,
            detected_at=now,
        )
        session.add(period)
        await session.flush()
        items.append(
            OfflineItem(
                sensor_id=sensor.id,
                vehicle_id=sensor.vehicle_id,
                offline_period_id=period.id,
                last_seen_at=sensor.last_seen_at,
            )
        )
    await session.commit()
    event = SensorsOfflineDetected(detected_at=now, items=items)
    if items:
        await events.publish(SENSORS_OFFLINE_DETECTED, event)
    return event


async def list_offline_periods(
    session: AsyncSession,
    sensor_id: uuid.UUID,
    params: PageParams,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[Sequence[SensorOfflinePeriod], int]:
    await get_sensor(session, sensor_id)
    return await repository.list_periods(
        session, sensor_id, offset=params.offset, limit=params.limit, start=start, end=end
    )


async def sensor_of_vehicle(session: AsyncSession, vehicle_id: uuid.UUID) -> Sensor | None:
    """The truck's active sensor (truck page)."""
    return await repository.active_sensor_of_vehicle(session, vehicle_id)


async def offline_periods_between(
    session: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    vehicle_id: uuid.UUID | None = None,
    limit: int = 10_000,
) -> Sequence[SensorOfflinePeriod]:
    """Offline periods of every sensor that started in [start, end) (reports.md)."""
    return await repository.periods_between(
        session, start=start, end=end, vehicle_id=vehicle_id, limit=limit
    )
