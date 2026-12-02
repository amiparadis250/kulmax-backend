"""Trucks, mounted under `/api/v1/ops`. See docs/specs/vehicles.md."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ADMINS, ALL_ROLES, OPERATIONS
from app.features.vehicles import service
from app.features.vehicles.models import VehicleType
from app.features.vehicles.schemas import InServiceIn, VehicleCreate, VehicleRead, VehicleUpdate

router = APIRouter(prefix="/vehicles", tags=["ops-vehicles"], responses=ERROR_RESPONSES)


# Every role reads the truck list (the accountant picks a truck when recording a sale).
@router.get("", response_model=Page[VehicleRead], dependencies=[Depends(require_roles(*ALL_ROLES))])
async def list_vehicles(
    params: PageParams = Depends(page_params),
    type: VehicleType | None = None,
    in_service: bool | None = None,
    is_active: bool | None = None,
    q: str | None = Query(None, max_length=20, description="Plate"),
    session: AsyncSession = Depends(get_session),
) -> Page[VehicleRead]:
    vehicles, total = await service.list_vehicles(
        session, params, vehicle_type=type, in_service=in_service, is_active=is_active, search=q
    )
    return Page(
        items=[VehicleRead.model_validate(v) for v in vehicles],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post(
    "",
    response_model=VehicleRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_roles(*ADMINS))],
)
async def create_vehicle(
    data: VehicleCreate, session: AsyncSession = Depends(get_session)
) -> VehicleRead:
    return VehicleRead.model_validate(await service.create_vehicle(session, data))


@router.get(
    "/{vehicle_id}",
    response_model=VehicleRead,
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def get_vehicle(
    vehicle_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> VehicleRead:
    return VehicleRead.model_validate(await service.get_vehicle(session, vehicle_id))


@router.patch(
    "/{vehicle_id}", response_model=VehicleRead, dependencies=[Depends(require_roles(*ADMINS))]
)
async def update_vehicle(
    vehicle_id: uuid.UUID, data: VehicleUpdate, session: AsyncSession = Depends(get_session)
) -> VehicleRead:
    return VehicleRead.model_validate(await service.update_vehicle(session, vehicle_id, data))


@router.put(
    "/{vehicle_id}/in-service",
    response_model=VehicleRead,
    dependencies=[Depends(require_roles(*OPERATIONS))],
)
async def set_in_service(
    vehicle_id: uuid.UUID, data: InServiceIn, session: AsyncSession = Depends(get_session)
) -> VehicleRead:
    """Park a truck / put it back in service (admin and dispatcher)."""
    return VehicleRead.model_validate(
        await service.set_in_service(session, vehicle_id, data.in_service)
    )
