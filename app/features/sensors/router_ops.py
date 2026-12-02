"""Sensors, mounted under `/api/v1/ops`. Reads: admin + dispatcher; writes and tokens: admin."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ADMINS, OPERATIONS
from app.features.sensors import service
from app.features.sensors.schemas import (
    OfflinePeriodRead,
    SensorCreate,
    SensorCreated,
    SensorRead,
    SensorTokenRead,
    SensorUpdate,
)

router = APIRouter(prefix="/sensors", tags=["ops-sensors"], responses=ERROR_RESPONSES)


@router.get("", response_model=Page[SensorRead], dependencies=[Depends(require_roles(*OPERATIONS))])
async def list_sensors(
    params: PageParams = Depends(page_params),
    vehicle_id: uuid.UUID | None = None,
    is_active: bool | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[SensorRead]:
    sensors, total = await service.list_sensors(
        session, params, vehicle_id=vehicle_id, is_active=is_active
    )
    return Page(
        items=[service.to_read(s) for s in sensors],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post(
    "",
    response_model=SensorCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_roles(*ADMINS))],
)
async def create_sensor(
    data: SensorCreate, session: AsyncSession = Depends(get_session)
) -> SensorCreated:
    """The device token is in this response only: copy it into the gateway now."""
    sensor, token = await service.create_sensor(session, data)
    return SensorCreated(**service.to_read(sensor).model_dump(), device_token=token)


@router.get(
    "/{sensor_id}", response_model=SensorRead, dependencies=[Depends(require_roles(*OPERATIONS))]
)
async def get_sensor(
    sensor_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> SensorRead:
    return service.to_read(await service.get_sensor(session, sensor_id))


@router.patch(
    "/{sensor_id}", response_model=SensorRead, dependencies=[Depends(require_roles(*ADMINS))]
)
async def update_sensor(
    sensor_id: uuid.UUID, data: SensorUpdate, session: AsyncSession = Depends(get_session)
) -> SensorRead:
    return service.to_read(await service.update_sensor(session, sensor_id, data))


@router.post(
    "/{sensor_id}/rotate-token",
    response_model=SensorTokenRead,
    dependencies=[Depends(require_roles(*ADMINS))],
)
async def rotate_token(
    sensor_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> SensorTokenRead:
    """The old token stops working immediately."""
    return SensorTokenRead(device_token=await service.rotate_token(session, sensor_id))


@router.get(
    "/{sensor_id}/offline-periods",
    response_model=Page[OfflinePeriodRead],
    dependencies=[Depends(require_roles(*OPERATIONS))],
)
async def offline_periods(
    sensor_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    from_: datetime | None = Query(None, alias="from"),
    to: datetime | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[OfflinePeriodRead]:
    periods, total = await service.list_offline_periods(
        session, sensor_id, params, start=from_, end=to
    )
    return Page(
        items=[OfflinePeriodRead.model_validate(p) for p in periods],
        total=total,
        page=params.page,
        limit=params.limit,
    )
