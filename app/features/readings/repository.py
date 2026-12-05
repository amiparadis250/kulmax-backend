"""DB queries for `readings`. Only `readings.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.readings.models import IngestUnmatched, Reading


async def insert_new(session: AsyncSession, values: dict[str, object]) -> uuid.UUID | None:
    """Insert one reading; None when (truck, measured_at) already exists (gateway retry)."""
    result = await session.execute(
        insert(Reading)
        .values(id=uuid.uuid4(), **values)
        .on_conflict_do_nothing(constraint="uq_readings_vehicle_measured_at")
        .returning(Reading.id)
    )
    return result.scalar_one_or_none()


async def existing_times(
    session: AsyncSession, vehicle_id: uuid.UUID, times: Sequence[datetime]
) -> set[datetime]:
    """Which of these `measured_at` the truck already has (test keys count duplicates this way)."""
    if not times:
        return set()
    result = await session.execute(
        select(Reading.measured_at).where(
            Reading.vehicle_id == vehicle_id, Reading.measured_at.in_(list(times))
        )
    )
    return set(result.scalars().all())


def add_unmatched(session: AsyncSession, row: IngestUnmatched) -> None:
    session.add(row)


async def list_unmatched(session: AsyncSession, limit: int) -> Sequence[IngestUnmatched]:
    result = await session.execute(
        select(IngestUnmatched).order_by(IngestUnmatched.received_at.desc()).limit(limit)
    )
    return result.scalars().all()


async def newest_since(
    session: AsyncSession, vehicle_id: uuid.UUID, since: datetime
) -> datetime | None:
    """The truck's newest `measured_at` at or after `since` (the no-data check)."""
    return await session.scalar(
        select(func.max(Reading.measured_at)).where(
            Reading.vehicle_id == vehicle_id, Reading.measured_at >= since
        )
    )


async def list_readings(
    session: AsyncSession,
    *,
    vehicle_id: uuid.UUID | None,
    order_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
    offset: int,
    limit: int,
) -> tuple[Sequence[Reading], int]:
    query = select(Reading)
    if vehicle_id is not None:
        query = query.where(Reading.vehicle_id == vehicle_id)
    if order_id is not None:
        query = query.where(Reading.order_id == order_id)
    if start is not None:
        query = query.where(Reading.measured_at >= start)
    if end is not None:
        query = query.where(Reading.measured_at <= end)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(
        query.order_by(Reading.measured_at, Reading.id).offset(offset).limit(limit)
    )
    return result.scalars().all(), total or 0


async def previous(
    session: AsyncSession, vehicle_id: uuid.UUID, before: datetime
) -> Reading | None:
    result = await session.execute(
        select(Reading)
        .where(Reading.vehicle_id == vehicle_id, Reading.measured_at < before)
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
    return {r.vehicle_id: r for r in result.scalars().all()}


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
