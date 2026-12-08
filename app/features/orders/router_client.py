"""Client portal orders, mounted under `/api/v1/client`. Every query is filtered by the token's
client id; another client's order is a 404 (ADR 0006)."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentClient, get_verified_client
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.features.orders import service
from app.features.orders.models import OrderStatus
from app.features.orders.schemas import (
    OrderCancelIn,
    OrderClientCreate,
    OrderClientListOut,
    OrderClientOut,
    OrderClientUpdate,
)

router = APIRouter(prefix="/orders", tags=["client-orders"], responses=ERROR_RESPONSES)


@router.post("", response_model=OrderClientOut, status_code=status.HTTP_201_CREATED)
async def create_order(
    data: OrderClientCreate,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> OrderClientOut:
    order = await service.create_client_order(session, client, data)
    return await service.to_client_out(session, order)


@router.get("", response_model=Page[OrderClientListOut])
async def list_orders(
    params: PageParams = Depends(page_params),
    status: list[OrderStatus] = Query(default=[]),
    from_: date | None = Query(None, alias="from", description="Created on or after (Kigali date)"),
    to: date | None = Query(None, description="Created on or before (Kigali date)"),
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> Page[OrderClientListOut]:
    orders, total = await service.list_client_orders(
        session, client.id, params, statuses=status, created_from=from_, created_to=to
    )
    return Page(
        items=await service.to_client_list(session, orders),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.get("/{order_id}", response_model=OrderClientOut)
async def get_order(
    order_id: uuid.UUID,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> OrderClientOut:
    order = await service.get_client_order(session, client.id, order_id)
    return await service.to_client_out(session, order)


@router.patch("/{order_id}", response_model=OrderClientOut)
async def update_order(
    order_id: uuid.UUID,
    data: OrderClientUpdate,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> OrderClientOut:
    order = await service.update_client_order(session, client.id, order_id, data)
    return await service.to_client_out(session, order)


@router.post("/{order_id}/cancel", response_model=OrderClientOut)
async def cancel_order(
    order_id: uuid.UUID,
    data: OrderCancelIn | None = None,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> OrderClientOut:
    order = await service.cancel_client_order(session, client.id, order_id, data or OrderCancelIn())
    return await service.to_client_out(session, order)
