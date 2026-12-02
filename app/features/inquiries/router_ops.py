"""Website inquiries for the admin, mounted under `/api/v1/ops`."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ADMINS
from app.features.inquiries import service
from app.features.inquiries.models import InquiryStatus
from app.features.inquiries.schemas import InquiryOpsOut

router = APIRouter(prefix="/inquiries", tags=["ops-inquiries"], responses=ERROR_RESPONSES)


@router.get("", response_model=Page[InquiryOpsOut], dependencies=[Depends(require_roles(*ADMINS))])
async def list_inquiries(
    params: PageParams = Depends(page_params),
    status: InquiryStatus | None = None,
    q: str | None = Query(None, max_length=100, description="Name, email, company or goods"),
    session: AsyncSession = Depends(get_session),
) -> Page[InquiryOpsOut]:
    inquiries, total = await service.list_inquiries(session, params, status=status, search=q)
    return Page(
        items=await service.to_ops_out(session, inquiries),
        total=total,
        page=params.page,
        limit=params.limit,
    )


@router.post("/{inquiry_id}/handle", response_model=InquiryOpsOut)
async def handle_inquiry(
    inquiry_id: uuid.UUID,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> InquiryOpsOut:
    inquiry = await service.set_handled(session, inquiry_id, user, handled=True)
    return (await service.to_ops_out(session, [inquiry]))[0]


@router.post("/{inquiry_id}/reopen", response_model=InquiryOpsOut)
async def reopen_inquiry(
    inquiry_id: uuid.UUID,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> InquiryOpsOut:
    inquiry = await service.set_handled(session, inquiry_id, user, handled=False)
    return (await service.to_ops_out(session, [inquiry]))[0]
