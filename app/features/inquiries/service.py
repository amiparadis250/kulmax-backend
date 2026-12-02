"""Business rules for website inquiries; the public interface of the `inquiries` feature.

See docs/specs/inquiries.md.
"""

import uuid
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events, rate_limit
from app.core.auth import CurrentUser
from app.core.errors import ConflictError, NotFoundError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.inquiries import repository
from app.features.inquiries.events import INQUIRY_RECEIVED, InquiryReceived
from app.features.inquiries.models import Inquiry, InquiryStatus
from app.features.inquiries.schemas import InquiryIn, InquiryOpsOut
from app.features.users import service as users_service

RECEIVED_MESSAGE = "Thank you. Your request has been received and our team will reply shortly."
INQUIRIES_PER_IP = (5, timedelta(hours=1))


async def submit(session: AsyncSession, data: InquiryIn, *, ip: str) -> str:
    await rate_limit.hit(
        session, f"inquiry:{ip}", limit=INQUIRIES_PER_IP[0], window=INQUIRIES_PER_IP[1]
    )
    inquiry = Inquiry(**data.model_dump(), status=InquiryStatus.NEW)
    inquiry.email = inquiry.email.strip().lower()
    session.add(inquiry)
    await session.commit()
    await events.publish(
        INQUIRY_RECEIVED,
        InquiryReceived(inquiry_id=inquiry.id, name=inquiry.name, email=inquiry.email),
    )
    return RECEIVED_MESSAGE


async def to_ops_out(session: AsyncSession, inquiries: Sequence[Inquiry]) -> list[InquiryOpsOut]:
    names = await users_service.names_by_ids(
        session, {i.handled_by for i in inquiries if i.handled_by is not None}
    )
    return [
        InquiryOpsOut.model_validate(i).model_copy(
            update={"handled_by_name": names.get(i.handled_by) if i.handled_by else None}
        )
        for i in inquiries
    ]


async def list_inquiries(
    session: AsyncSession,
    params: PageParams,
    *,
    status: InquiryStatus | None = None,
    search: str | None = None,
) -> tuple[Sequence[Inquiry], int]:
    return await repository.list_inquiries(
        session, offset=params.offset, limit=params.limit, status=status, search=search
    )


async def _get(session: AsyncSession, inquiry_id: uuid.UUID) -> Inquiry:
    inquiry = await repository.get_by_id(session, inquiry_id)
    if inquiry is None:
        raise NotFoundError("Inquiry not found", details={"inquiry_id": str(inquiry_id)})
    return inquiry


async def set_handled(
    session: AsyncSession, inquiry_id: uuid.UUID, user: CurrentUser, *, handled: bool
) -> Inquiry:
    inquiry = await _get(session, inquiry_id)
    target = InquiryStatus.HANDLED if handled else InquiryStatus.NEW
    if inquiry.status == target:
        raise ConflictError(f"Inquiry is already {target.value}", code=f"already_{target.value}")
    inquiry.status = target
    inquiry.handled_by = user.id if handled else None
    inquiry.handled_at = utcnow() if handled else None
    await session.commit()
    await session.refresh(inquiry)
    return inquiry
