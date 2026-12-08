"""Client portal: the payments on one of the client's own orders (tag `client-orders`)."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentClient, get_verified_client
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.features.orders import service as orders_service
from app.features.sales import service
from app.features.sales.schemas import PaymentClientOut

router = APIRouter(tags=["client-orders"], responses=ERROR_RESPONSES)


@router.get("/orders/{order_id}/payments", response_model=Page[PaymentClientOut])
async def order_payments(
    order_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> Page[PaymentClientOut]:
    # Ownership first: another client's order is a 404 (ADR 0006).
    await orders_service.get_client_order(session, client.id, order_id)
    sales, total = await service.list_for_order(session, order_id, params)
    return Page(items=service.to_client(sales), total=total, page=params.page, limit=params.limit)
