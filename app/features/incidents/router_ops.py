"""Incidents, mounted under `/api/v1/ops`. Read + acknowledge: admin, dispatcher. Resolve: admin."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ADMINS, OPERATIONS
from app.features.incidents import service
from app.features.incidents.models import IncidentStatus, IncidentType
from app.features.incidents.repository import IncidentFilters
from app.features.incidents.schemas import (
    IncidentDetail,
    IncidentRead,
    IncidentSettingsRead,
    IncidentSettingsUpdate,
    ResolveIn,
)

router = APIRouter(prefix="/incidents", tags=["ops-incidents"], responses=ERROR_RESPONSES)
READERS = [Depends(require_roles(*OPERATIONS))]


@router.get("", response_model=Page[IncidentRead], dependencies=READERS)
async def list_incidents(
    params: PageParams = Depends(page_params),
    status: list[IncidentStatus] = Query(default=[]),
    type: IncidentType | None = None,
    vehicle_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
    from_: datetime | None = Query(None, alias="from"),
    to: datetime | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[IncidentRead]:
    rows, total = await service.list_incidents(
        session,
        params,
        IncidentFilters(
            statuses=status,
            type=type,
            vehicle_id=vehicle_id,
            order_id=order_id,
            start=from_,
            end=to,
        ),
    )
    return Page(
        items=await service.to_read(session, rows),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.get("/active", response_model=list[IncidentRead], dependencies=READERS)
async def active(session: AsyncSession = Depends(get_session)) -> list[IncidentRead]:
    """Open and acknowledged incidents, newest first."""
    return await service.to_read(session, await service.active(session))


@router.get(
    "/settings",
    response_model=IncidentSettingsRead,
    dependencies=[Depends(require_roles(*ADMINS))],
)
async def get_settings(session: AsyncSession = Depends(get_session)) -> IncidentSettingsRead:
    """How long each condition must last before an incident opens (minutes)."""
    return await service.get_settings(session)


@router.put(
    "/settings",
    response_model=IncidentSettingsRead,
    dependencies=[Depends(require_roles(*ADMINS))],
)
async def update_settings(
    data: IncidentSettingsUpdate, session: AsyncSession = Depends(get_session)
) -> IncidentSettingsRead:
    return await service.update_settings(session, data)


@router.get("/{incident_id}", response_model=IncidentDetail, dependencies=READERS)
async def detail(
    incident_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> IncidentDetail:
    return await service.detail(session, incident_id)


@router.post("/{incident_id}/acknowledge", response_model=IncidentRead)
async def acknowledge(
    incident_id: uuid.UUID,
    user: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> IncidentRead:
    incident = await service.acknowledge(session, user, incident_id)
    return (await service.to_read(session, [incident]))[0]


@router.post("/{incident_id}/resolve", response_model=IncidentRead)
async def resolve(
    incident_id: uuid.UUID,
    data: ResolveIn,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> IncidentRead:
    incident = await service.resolve(session, user, incident_id, data.resolution_note)
    return (await service.to_read(session, [incident]))[0]
