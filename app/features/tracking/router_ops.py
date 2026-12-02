"""GPS for the live map and route history, mounted under `/api/v1/ops` (admin, dispatcher)."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.roles import OPERATIONS
from app.features.tracking import service
from app.features.tracking.schemas import PositionRead, VehiclePositionRead

router = APIRouter(
    prefix="/tracking",
    tags=["ops-tracking"],
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_roles(*OPERATIONS))],
)


@router.get("/latest", response_model=list[VehiclePositionRead])
async def latest(session: AsyncSession = Depends(get_session)) -> list[VehiclePositionRead]:
    """Each active truck's latest position; `stale` when older than 10 minutes."""
    return await service.latest_positions(session)


@router.get("/route", response_model=list[PositionRead])
async def route(
    vehicle_id: uuid.UUID,
    from_: datetime = Query(alias="from"),
    to: datetime = Query(),
    session: AsyncSession = Depends(get_session),
) -> list[PositionRead]:
    """Where a truck went between two times (at most 7 days), oldest first."""
    return await service.route(session, vehicle_id, from_, to)
