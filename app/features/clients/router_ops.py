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
from app.features.clients.schemas import (
    ClientDetailOpsOut,
    ClientListOpsOut,
    ClientMoney,
    ClientOpsOut,
)
from app.features.orders import service as orders_service

router = APIRouter(prefix="/clients", tags=["ops-clients"], responses=ERROR_RESPONSES)


@router.get(
    "", response_model=Page[ClientListOpsOut], dependencies=[Depends(require_roles(*ALL_ROLES))]
)
async def list_clients(
    params: PageParams = Depends(page_params),
    q: str | None = Query(None, max_length=100, description="Name, company, email or phone"),
    type: ClientType | None = None,
    is_active: bool | None = None,
    email_verified: bool | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[ClientListOpsOut]:
    clients, total = await service.list_clients(
        session,
        params,
        search=q,
        client_type=type,
        is_active=is_active,
        email_verified=email_verified,
    )
    stats = await orders_service.client_order_stats(session, [c.id for c in clients])
    return Page(
        items=[
            ClientListOpsOut(
                **ClientOpsOut.model_validate(c).model_dump(),
                orders_count=stats[c.id].orders_count,
                owed_rwf=stats[c.id].owed_rwf,
            )
            for c in clients
        ],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.get(
    "/{client_id}",
    response_model=ClientDetailOpsOut,
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def get_client(
    client_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> ClientDetailOpsOut:
    """Profile + order counts by status + 20 most recent orders + money (via `orders.service`)."""
    client = await service.get_client(session, client_id)
    stats = (await orders_service.client_order_stats(session, [client.id]))[client.id]
    return ClientDetailOpsOut(
        **ClientOpsOut.model_validate(client).model_dump(),
        order_counts=stats.order_counts,
        recent_orders=await orders_service.recent_orders_for_client(session, client.id),
        totals=ClientMoney(
            ordered_rwf=stats.ordered_rwf,
            paid_rwf=stats.paid_rwf,
            owed_rwf=stats.owed_rwf,
            open_rwf=stats.open_rwf,
        ),
    )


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
