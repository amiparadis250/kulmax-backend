"""Staff notifications, mounted under `/api/v1/ops`. Phase 2: the dashboard feed (the bell)."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ALL_ROLES
from app.features.notifications import service
from app.features.notifications.schemas import DashboardNotificationRead

router = APIRouter(prefix="/notifications", tags=["ops-notifications"], responses=ERROR_RESPONSES)


@router.get(
    "/feed",
    response_model=Page[DashboardNotificationRead],
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def list_feed(
    params: PageParams = Depends(page_params),
    unread: bool | None = None,
    session: AsyncSession = Depends(get_session),
) -> Page[DashboardNotificationRead]:
    entries, total = await service.list_feed(session, params, unread=unread)
    return Page(
        items=[DashboardNotificationRead.model_validate(e) for e in entries],
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post(
    "/feed/{notification_id}/read",
    response_model=DashboardNotificationRead,
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def mark_read(
    notification_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> DashboardNotificationRead:
    return DashboardNotificationRead.model_validate(
        await service.mark_feed_read(session, notification_id)
    )
