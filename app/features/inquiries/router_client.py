"""Public website contact form, mounted under `/api/v1/client`."""

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES, RATE_LIMITED_RESPONSES
from app.core.rate_limit import client_ip
from app.features.inquiries import service
from app.features.inquiries.schemas import InquiryIn, InquiryReceivedOut

router = APIRouter(prefix="/inquiries", tags=["client-inquiries"], responses=ERROR_RESPONSES)


@router.post(
    "",
    response_model=InquiryReceivedOut,
    status_code=status.HTTP_201_CREATED,
    responses=RATE_LIMITED_RESPONSES,
)
async def submit_inquiry(
    data: InquiryIn, request: Request, session: AsyncSession = Depends(get_session)
) -> InquiryReceivedOut:
    # Public: website visitors have no account. Rate-limited per IP.
    return InquiryReceivedOut(message=await service.submit(session, data, ip=client_ip(request)))
