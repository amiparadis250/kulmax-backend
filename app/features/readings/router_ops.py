"""Temperature history (staff, `/api/v1/ops`) and device ingest (`/api/v1/ingest`)."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams
from app.core.roles import OPERATIONS
from app.features.readings import service
from app.features.readings.adapters import KulmaxV1Payload
from app.features.readings.schemas import IngestResult, LatestReadingRead, ReadingRead

router = APIRouter(
    prefix="/readings",
    tags=["ops-readings"],
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_roles(*OPERATIONS))],
)


@router.get("", response_model=Page[ReadingRead])
async def list_readings(
    vehicle_id: uuid.UUID | None = None,
    sensor_id: uuid.UUID | None = None,
    from_: datetime | None = Query(None, alias="from"),
    to: datetime | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(200, ge=1, le=1000, description="Up to 1000 readings per page"),
    session: AsyncSession = Depends(get_session),
) -> Page[ReadingRead]:
    """Readings of one truck or sensor, oldest first (charts)."""
    params = PageParams(page=page, limit=limit)
    rows, total = await service.list_readings(
        session, params, vehicle_id=vehicle_id, sensor_id=sensor_id, start=from_, end=to
    )
    return Page(items=[service.to_read(r) for r in rows], total=total, page=page, limit=limit)


@router.get("/latest", response_model=list[LatestReadingRead])
async def latest(session: AsyncSession = Depends(get_session)) -> list[LatestReadingRead]:
    return await service.latest(session)


ingest_router = APIRouter(tags=["ingest"], responses=ERROR_RESPONSES)


# Public: no user token. The device authenticates with its own token (X-Device-Token header,
# or `device_token` in the body when the gateway cannot set headers).
@ingest_router.post("/readings", response_model=IngestResult)
async def ingest_readings(
    payload: KulmaxV1Payload,
    x_device_token: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> IngestResult:
    return await service.ingest(session, payload, x_device_token)
