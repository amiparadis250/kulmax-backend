"""Business rules for `tracking`; the public interface of the feature. See docs/specs/tracking.md.

Positions arrive inside gateway readings (`readings` calls `record_positions`). The latest
position per truck only moves forward in time; the heading is worked out here from the last two
points when the truck moved more than ~50 m.
"""

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BusinessRuleError
from app.core.time import utcnow
from app.features.tracking.models import Position, VehiclePosition
from app.features.tracking.schemas import PositionRead, VehiclePositionRead
from app.features.vehicles import service as vehicles_service

STALE_AFTER = timedelta(minutes=10)
MIN_MOVE_FOR_HEADING_M = 50
MAX_ROUTE_SPAN = timedelta(days=7)


@dataclass(frozen=True)
class PositionIn:
    measured_at: datetime
    lat: float
    lng: float
    speed_kmh: float | None


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in metres (haversine)."""
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    """Compass bearing from point 1 to point 2, 0-359 (0 = north)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return round(math.degrees(math.atan2(x, y)) + 360) % 360


async def record_positions(
    session: AsyncSession,
    sensor_id: uuid.UUID,
    vehicle_id: uuid.UUID | None,
    points: Sequence[PositionIn],
) -> int:
    """Store new points (duplicates ignored) and move the truck's latest position forward.
    No commit: called inside the ingest transaction. Returns how many points were new."""
    stored = 0
    for p in sorted(points, key=lambda x: x.measured_at):
        result = await session.execute(
            insert(Position)
            .values(
                id=uuid.uuid4(),
                sensor_id=sensor_id,
                vehicle_id=vehicle_id,
                measured_at=p.measured_at,
                lat=Decimal(str(p.lat)),
                lng=Decimal(str(p.lng)),
                speed_kmh=None if p.speed_kmh is None else Decimal(str(p.speed_kmh)),
            )
            .on_conflict_do_nothing(constraint="uq_positions_sensor_measured_at")
            .returning(Position.id)
        )
        if result.scalar_one_or_none() is None:
            continue
        stored += 1
        if vehicle_id is not None:
            await _move_latest(session, vehicle_id, p)
    return stored


async def _move_latest(session: AsyncSession, vehicle_id: uuid.UUID, p: PositionIn) -> None:
    latest = (
        await session.execute(
            select(VehiclePosition)
            .where(VehiclePosition.vehicle_id == vehicle_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if latest is None:
        session.add(
            VehiclePosition(
                vehicle_id=vehicle_id,
                lat=Decimal(str(p.lat)),
                lng=Decimal(str(p.lng)),
                speed_kmh=None if p.speed_kmh is None else Decimal(str(p.speed_kmh)),
                heading_deg=None,
                measured_at=p.measured_at,
            )
        )
        await session.flush()
        return
    if p.measured_at <= latest.measured_at:
        return  # a late point never moves the truck backwards
    old_lat, old_lng = float(latest.lat), float(latest.lng)
    if distance_m(old_lat, old_lng, p.lat, p.lng) > MIN_MOVE_FOR_HEADING_M:
        latest.heading_deg = bearing_deg(old_lat, old_lng, p.lat, p.lng)
    latest.lat, latest.lng = Decimal(str(p.lat)), Decimal(str(p.lng))
    latest.speed_kmh = None if p.speed_kmh is None else Decimal(str(p.speed_kmh))
    latest.measured_at = p.measured_at


def _read(v: VehiclePosition, plate: str, now: datetime) -> VehiclePositionRead:
    return VehiclePositionRead(
        vehicle_id=v.vehicle_id,
        plate=plate,
        lat=float(v.lat),
        lng=float(v.lng),
        speed_kmh=None if v.speed_kmh is None else float(v.speed_kmh),
        heading_deg=v.heading_deg,
        measured_at=v.measured_at,
        stale=now - v.measured_at > STALE_AFTER,
    )


async def latest_positions(session: AsyncSession) -> list[VehiclePositionRead]:
    """Latest position of every active truck that has one (the live map)."""
    rows = (await session.execute(select(VehiclePosition))).scalars().all()
    plates = await vehicles_service.plates_by_ids(
        session, {r.vehicle_id for r in rows}, active_only=True
    )
    now = utcnow()
    return [_read(r, plates[r.vehicle_id], now) for r in rows if r.vehicle_id in plates]


async def latest_position(
    session: AsyncSession, vehicle_id: uuid.UUID
) -> VehiclePositionRead | None:
    row = await session.get(VehiclePosition, vehicle_id, populate_existing=True)
    if row is None:
        return None
    plates = await vehicles_service.plates_by_ids(session, {vehicle_id})
    return _read(row, plates.get(vehicle_id, ""), utcnow())


async def route(
    session: AsyncSession, vehicle_id: uuid.UUID, start: datetime, end: datetime
) -> list[PositionRead]:
    if end <= start or end - start > MAX_ROUTE_SPAN:
        raise BusinessRuleError("Choose a time range of at most 7 days", code="invalid_range")
    rows = (
        (
            await session.execute(
                select(Position)
                .where(
                    Position.vehicle_id == vehicle_id,
                    Position.measured_at >= start,
                    Position.measured_at <= end,
                )
                .order_by(Position.measured_at)
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    return [
        PositionRead(
            lat=float(r.lat),
            lng=float(r.lng),
            speed_kmh=None if r.speed_kmh is None else float(r.speed_kmh),
            measured_at=r.measured_at,
        )
        for r in rows
    ]
