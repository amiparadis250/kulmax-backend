"""Staff view of clients, mounted under `/api/v1/ops`."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ALL_ROLES, MANAGERS
from app.features.clients import service
from app.features.clients.models import ClientType
from app.features.clients.schemas import ClientOpsOut

router = APIRouter(prefix="/clients", tags=["ops-clients"], responses=ERROR_RESPONSES)


@router.get(
    "", response_model=Page[ClientOpsOut], dependencies=[Depends(require_roles(*ALL_ROLES))]
)
async def list_clients(
    params: PageParams = Depends(page_params),
    q: str | None = Query(None, max_length=100, description="Name, company, email or phone"),
    type: ClientType | None = None,
    is_active: bool | None = None,
    email_verified: bool | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[ClientOpsOut]:
    clients, total = await service.list_clients(
        session,
        params,
        search=q,
        client_type=type,
        is_active=is_active,
        email_verified=email_verified,
    )
    return Page(
        items=[ClientOpsOut.model_validate(c) for c in clients],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.get(
    "/{client_id}",
    response_model=ClientOpsOut,
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def get_client(
    client_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> ClientOpsOut:
    return ClientOpsOut.model_validate(await service.get_client(session, client_id))


@router.post(
    "/{client_id}/deactivate",
    response_model=ClientOpsOut,
    dependencies=[Depends(require_roles(*MANAGERS))],
)
async def deactivate_client(
    client_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> ClientOpsOut:
    return ClientOpsOut.model_validate(await service.set_active(session, client_id, active=False))


@router.post(
    "/{client_id}/reactivate",
    response_model=ClientOpsOut,
    dependencies=[Depends(require_roles(*MANAGERS))],
)
async def reactivate_client(
    client_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> ClientOpsOut:
    return ClientOpsOut.model_validate(await service.set_active(session, client_id, active=True))
