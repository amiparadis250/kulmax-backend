"""DB queries for inquiries. Only `inquiries.service` may import this module."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.inquiries.models import Inquiry, InquiryStatus


async def get_by_id(session: AsyncSession, inquiry_id: uuid.UUID) -> Inquiry | None:
    return await session.get(Inquiry, inquiry_id)


async def list_inquiries(
    session: AsyncSession,
    *,
    offset: int,
    limit: int,
    status: InquiryStatus | None = None,
    search: str | None = None,
) -> tuple[Sequence[Inquiry], int]:
    query = select(Inquiry)
    if status is not None:
        query = query.where(Inquiry.status == status)
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(
            or_(
                Inquiry.name.ilike(pattern),
                Inquiry.email.ilike(pattern),
                Inquiry.company.ilike(pattern),
                Inquiry.commodity.ilike(pattern),
            )
        )
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(
        query.order_by(Inquiry.created_at.desc(), Inquiry.id).offset(offset).limit(limit)
    )
    return result.scalars().all(), total or 0
