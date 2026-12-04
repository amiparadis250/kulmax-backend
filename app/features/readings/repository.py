"""DB queries for `readings`. Only `readings.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.readings.models import Reading


async def insert_new(session: AsyncSession, values: dict[str, object]) -> uuid.UUID | None:
    """Insert one reading; None when (sensor, measured_at) already exists (gateway retry)."""
    result = await session.execute(
        insert(Reading)
        .values(id=uuid.uuid4(), **values)
        .on_conflict_do_nothing(constraint="uq_readings_sensor_measured_at")
        .returning(Reading.id)
    )
    return result.scalar_one_or_none()


async def list_readings(
    session: AsyncSession,
    *,
    vehicle_id: uuid.UUID | None,
    sensor_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
    offset: int,
    limit: int,
) -> tuple[Sequence[Reading], int]:
    query = select(Reading)
    if vehicle_id is not None:
        query = query.where(Reading.vehicle_id == vehicle_id)
    if sensor_id is not None:
        query = query.where(Reading.sensor_id == sensor_id)
    if start is not None:
        query = query.where(Reading.measured_at >= start)
    if end is not None:
        query = query.where(Reading.measured_at <= end)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(
        query.order_by(Reading.measured_at, Reading.id).offset(offset).limit(limit)
    )
    return result.scalars().all(), total or 0


async def previous(session: AsyncSession, sensor_id: uuid.UUID, before: datetime) -> Reading | None:
    result = await session.execute(
        select(Reading)
        .where(Reading.sensor_id == sensor_id, Reading.measured_at < before)
        .order_by(Reading.measured_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def latest_for_vehicles(
    session: AsyncSession, vehicle_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Reading]:
    if not vehicle_ids:
        return {}
    newest = (
        select(Reading.vehicle_id, func.max(Reading.measured_at).label("at"))
        .where(Reading.vehicle_id.in_(list(vehicle_ids)))
        .group_by(Reading.vehicle_id)
        .subquery()
    )
    result = await session.execute(
        select(Reading).join(
            newest,
            (Reading.vehicle_id == newest.c.vehicle_id) & (Reading.measured_at == newest.c.at),
        )
    )
    return {r.vehicle_id: r for r in result.scalars().all() if r.vehicle_id is not None}


async def temperature_buckets(
    session: AsyncSession,
    *,
    vehicle_id: uuid.UUID,
    start: datetime,
    end: datetime,
    size: timedelta | None,
    origin: datetime,
    limit: int,
) -> Sequence[tuple[datetime, Decimal, Decimal, Decimal, int]]:
    """(bucket_start, min, avg, max, count) per bucket of `size` (None: one per reading)."""
    window = (
        Reading.vehicle_id == vehicle_id,
        Reading.measured_at >= start,
        Reading.measured_at < end,
    )
    temp = Reading.temperature_c
    if size is None:
        query = select(Reading.measured_at, temp, temp, temp, literal(1)).where(*window)
        query = query.order_by(Reading.measured_at)
    else:
        bucket = func.date_bin(size, Reading.measured_at, origin).label("bucket")
        query = (
            select(bucket, func.min(temp), func.avg(temp), func.max(temp), func.count())
            .where(*window)
            .group_by(bucket)
            .order_by(bucket)
        )
    result = await session.execute(query.limit(limit))
    return [(at, low, mean, high, count) for at, low, mean, high, count in result.all()]
