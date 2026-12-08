"""Client side of order threads, mounted under `/api/v1/client` (tag `client-orders`).
Only the client's own orders; another client's order is a 404 (ADR 0006)."""

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentClient, get_verified_client
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES, RATE_LIMITED_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.features.order_messages import service
from app.features.order_messages.schemas import MessageClientOut, MessageIn
from app.features.orders import service as orders_service

router = APIRouter(
    prefix="/orders/{order_id}/messages", tags=["client-orders"], responses=ERROR_RESPONSES
)


@router.get("", response_model=Page[MessageClientOut])
async def list_messages(
    order_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> Page[MessageClientOut]:
    order = await orders_service.get_client_order(session, client.id, order_id)
    messages, total = await service.list_thread(session, order, params)
    return Page(
        items=await service.to_client_out(session, order, messages),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post(
    "",
    response_model=MessageClientOut,
    status_code=status.HTTP_201_CREATED,
    responses=RATE_LIMITED_RESPONSES,
)
async def post_message(
    order_id: uuid.UUID,
    data: MessageIn,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> MessageClientOut:
    order, message = await service.post_as_client(session, client, order_id, data.body)
    return (await service.to_client_out(session, order, [message]))[0]


@router.post("/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(
    order_id: uuid.UUID,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> Response:
    order = await orders_service.get_client_order(session, client.id, order_id)
    await service.mark_read(session, order, "client")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
