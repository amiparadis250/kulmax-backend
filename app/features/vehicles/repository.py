"""DB queries for `vehicles`. Only `vehicles.service` may import this module."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.vehicles.models import Vehicle, VehicleType


async def get(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle | None:
    result = await session.execute(
        select(Vehicle).where(Vehicle.id == vehicle_id).execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_by_plate(session: AsyncSession, plate: str) -> Vehicle | None:
    result = await session.execute(select(Vehicle).where(Vehicle.plate == plate))
    return result.scalar_one_or_none()


async def get_many(session: AsyncSession, ids: set[uuid.UUID]) -> Sequence[Vehicle]:
    return (await session.execute(select(Vehicle).where(Vehicle.id.in_(ids)))).scalars().all()


async def list_vehicles(
    session: AsyncSession,
    *,
    offset: int,
    limit: int,
    vehicle_type: VehicleType | None = None,
    in_service: bool | None = None,
    is_active: bool | None = None,
    search: str | None = None,
) -> tuple[Sequence[Vehicle], int]:
    query = select(Vehicle)
    if vehicle_type is not None:
        query = query.where(Vehicle.type == vehicle_type)
    if in_service is not None:
        query = query.where(Vehicle.in_service == in_service)
    if is_active is not None:
        query = query.where(Vehicle.is_active == is_active)
    if search:
        query = query.where(Vehicle.plate.ilike(f"%{search.replace(' ', '').upper()}%"))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(query.order_by(Vehicle.plate).offset(offset).limit(limit))
    return result.scalars().all(), total or 0


async def monitored_ids(session: AsyncSession) -> Sequence[uuid.UUID]:
    """Trucks watched for temperature and offline: active, in service and cold chain."""
    result = await session.execute(
        select(Vehicle.id).where(
            Vehicle.is_active.is_(True),
            Vehicle.in_service.is_(True),
            Vehicle.type == VehicleType.COLD_CHAIN,
        )
    )
    return result.scalars().all()
