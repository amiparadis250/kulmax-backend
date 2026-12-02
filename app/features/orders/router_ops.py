"""Staff orders, mounted under `/api/v1/ops`. See docs/specs/orders.md."""

import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ALL_ROLES, OPERATIONS
from app.features.orders import service
from app.features.orders.models import OrderSource, OrderStatus, ServiceType
from app.features.orders.schemas import (
    OrderOpsCreate,
    OrderOpsListOut,
    OrderOpsOut,
    OrderOpsUpdate,
    OrderStatusChange,
)

router = APIRouter(prefix="/orders", tags=["ops-orders"], responses=ERROR_RESPONSES)


@router.get(
    "", response_model=Page[OrderOpsListOut], dependencies=[Depends(require_roles(*ALL_ROLES))]
)
async def list_orders(
    params: PageParams = Depends(page_params),
    status: list[OrderStatus] = Query(default=[]),
    service_type: ServiceType | None = None,
    source: OrderSource | None = None,
    client_id: uuid.UUID | None = None,
    vehicle_id: uuid.UUID | None = None,
    from_: date | None = Query(None, alias="from", description="Created on or after (Kigali date)"),
    to: date | None = Query(None, description="Created on or before (Kigali date)"),
    collection_from: date | None = None,
    collection_to: date | None = None,
    has_unread: bool | None = Query(
        None, description="Orders with client messages not read by staff"
    ),
    payment_status: list[Literal["unpaid", "partly_paid", "paid", "overpaid"]] = Query(default=[]),
    q: str | None = Query(None, max_length=100, description="Reference, contact or company"),
    session: AsyncSession = Depends(get_session),
) -> Page[OrderOpsListOut]:
    orders, total = await service.list_ops_orders(
        session,
        params,
        service.OpsListQuery(
            statuses=status,
            service_type=service_type,
            source=source,
            client_id=client_id,
            vehicle_id=vehicle_id,
            created_from=from_,
            created_to=to,
            collection_from=collection_from,
            collection_to=collection_to,
            has_unread=has_unread,
            payment_statuses=payment_status,
            search=q,
        ),
    )
    return Page(
        items=await service.to_ops_list(session, orders),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post("", response_model=OrderOpsOut, status_code=status.HTTP_201_CREATED)
async def create_order(
    data: OrderOpsCreate,
    user: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> OrderOpsOut:
    return await service.to_ops_out(session, await service.create_ops_order(session, user, data))


@router.get(
    "/{order_id}", response_model=OrderOpsOut, dependencies=[Depends(require_roles(*ALL_ROLES))]
)
async def get_order(
    order_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> OrderOpsOut:
    return await service.to_ops_out(session, await service.get_order(session, order_id))


@router.patch("/{order_id}", response_model=OrderOpsOut)
async def update_order(
    order_id: uuid.UUID,
    data: OrderOpsUpdate,
    user: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> OrderOpsOut:
    # Changing the agreed price after confirmation is admin only (checked in the service).
    order = await service.update_ops_order(session, user, order_id, data)
    return await service.to_ops_out(session, order)


@router.post("/{order_id}/status", response_model=OrderOpsOut)
async def change_status(
    order_id: uuid.UUID,
    data: OrderStatusChange,
    user: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> OrderOpsOut:
    order = await service.change_status(session, user, order_id, data)
    return await service.to_ops_out(session, order)
