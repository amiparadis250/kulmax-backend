"""DB queries for `sensors`. Only `sensors.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sensors.models import Sensor, SensorOfflinePeriod


async def get(session: AsyncSession, sensor_id: uuid.UUID, *, lock: bool = False) -> Sensor | None:
    query = select(Sensor).where(Sensor.id == sensor_id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def get_by_token_hash(session: AsyncSession, token_hash: str) -> Sensor | None:
    result = await session.execute(select(Sensor).where(Sensor.token_hash == token_hash))
    return result.scalar_one_or_none()


async def get_by_device_id(session: AsyncSession, device_id: str) -> Sensor | None:
    result = await session.execute(select(Sensor).where(Sensor.device_id == device_id))
    return result.scalar_one_or_none()


async def active_sensor_of_vehicle(
    session: AsyncSession, vehicle_id: uuid.UUID, *, excluding: uuid.UUID | None = None
) -> Sensor | None:
    query = select(Sensor).where(Sensor.vehicle_id == vehicle_id, Sensor.is_active.is_(True))
    if excluding is not None:
        query = query.where(Sensor.id != excluding)
    return (await session.execute(query.limit(1))).scalar_one_or_none()


async def list_sensors(
    session: AsyncSession,
    *,
    offset: int,
    limit: int,
    vehicle_id: uuid.UUID | None = None,
    is_active: bool | None = None,
) -> tuple[Sequence[Sensor], int]:
    query = select(Sensor)
    if vehicle_id is not None:
        query = query.where(Sensor.vehicle_id == vehicle_id)
    if is_active is not None:
        query = query.where(Sensor.is_active == is_active)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(query.order_by(Sensor.device_id).offset(offset).limit(limit))
    return result.scalars().all(), total or 0


async def monitored_candidates(
    session: AsyncSession, vehicle_ids: Sequence[uuid.UUID]
) -> Sequence[Sensor]:
    """Active sensors on the given (monitored) trucks."""
    if not vehicle_ids:
        return []
    result = await session.execute(
        select(Sensor).where(Sensor.is_active.is_(True), Sensor.vehicle_id.in_(list(vehicle_ids)))
    )
    return result.scalars().all()


async def open_period(session: AsyncSession, sensor_id: uuid.UUID) -> SensorOfflinePeriod | None:
    result = await session.execute(
        select(SensorOfflinePeriod).where(
            SensorOfflinePeriod.sensor_id == sensor_id, SensorOfflinePeriod.ended_at.is_(None)
        )
    )
    return result.scalar_one_or_none()


async def sensors_with_open_period(session: AsyncSession) -> set[uuid.UUID]:
    rows = await session.execute(
        select(SensorOfflinePeriod.sensor_id).where(SensorOfflinePeriod.ended_at.is_(None))
    )
    return set(rows.scalars().all())


async def list_periods(
    session: AsyncSession,
    sensor_id: uuid.UUID,
    *,
    offset: int,
    limit: int,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[Sequence[SensorOfflinePeriod], int]:
    query = select(SensorOfflinePeriod).where(SensorOfflinePeriod.sensor_id == sensor_id)
    if start is not None:
        query = query.where(SensorOfflinePeriod.started_at >= start)
    if end is not None:
        query = query.where(SensorOfflinePeriod.started_at < end)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(
        query.order_by(SensorOfflinePeriod.started_at.desc()).offset(offset).limit(limit)
    )
    return result.scalars().all(), total or 0


async def periods_between(
    session: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    vehicle_id: uuid.UUID | None = None,
    limit: int,
) -> Sequence[SensorOfflinePeriod]:
    """Offline periods of every sensor that started in [start, end), newest first."""
    query = select(SensorOfflinePeriod).where(
        SensorOfflinePeriod.started_at >= start, SensorOfflinePeriod.started_at < end
    )
    if vehicle_id is not None:
        query = query.where(SensorOfflinePeriod.vehicle_id == vehicle_id)
    result = await session.execute(
        query.order_by(SensorOfflinePeriod.started_at.desc()).limit(limit)
    )
    return result.scalars().all()
