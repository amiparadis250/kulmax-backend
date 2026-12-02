"""Staff side of order threads, mounted under `/api/v1/ops` (tag `ops-orders`)."""

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ALL_ROLES, OPERATIONS
from app.features.order_messages import service
from app.features.order_messages.schemas import MessageIn, MessageOpsOut
from app.features.orders import service as orders_service

router = APIRouter(
    prefix="/orders/{order_id}/messages", tags=["ops-orders"], responses=ERROR_RESPONSES
)


@router.get(
    "", response_model=Page[MessageOpsOut], dependencies=[Depends(require_roles(*ALL_ROLES))]
)
async def list_messages(
    order_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    session: AsyncSession = Depends(get_session),
) -> Page[MessageOpsOut]:
    order = await orders_service.get_order(session, order_id)
    messages, total = await service.list_thread(session, order, params)
    return Page(
        items=await service.to_ops_out(session, order, messages),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post("", response_model=MessageOpsOut, status_code=status.HTTP_201_CREATED)
async def post_message(
    order_id: uuid.UUID,
    data: MessageIn,
    user: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> MessageOpsOut:
    order, message = await service.post_as_staff(session, user, order_id, data.body)
    return (await service.to_ops_out(session, order, [message]))[0]


@router.post("/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(
    order_id: uuid.UUID,
    _: CurrentUser = Depends(require_roles(*OPERATIONS)),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await service.mark_read(session, await orders_service.get_order(session, order_id), "staff")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
