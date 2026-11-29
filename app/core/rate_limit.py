"""DB-backed sliding-window rate limiter (works across several API workers, no Redis).

    await rate_limit.hit(session, f"login:{ip}:{email}", limit=10, window=timedelta(minutes=15))

Raises `RateLimitedError` (429, `Retry-After` header) when `limit` hits already happened for
`key` within `window`. Each allowed call records one hit and commits it immediately, so hits
count even when the rest of the request fails (e.g. a wrong password). Call it at the start of
a request, before any other writes. Old rows are deleted by a worker job (`delete_before`).
"""

import math
from datetime import datetime, timedelta

from fastapi import Request
from sqlalchemy import Index, String, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EntityMixin
from app.core.errors import RateLimitedError
from app.core.time import utcnow


class RateLimitEvent(EntityMixin, Base):
    __tablename__ = "rate_limit_events"
    __table_args__ = (Index("ix_rate_limit_events_key_created_at", "key", "created_at"),)

    key: Mapped[str] = mapped_column(String(200))


async def hit(session: AsyncSession, key: str, *, limit: int, window: timedelta) -> None:
    now = utcnow()
    # Serialise concurrent requests for the same key (lock released at commit).
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
    count, oldest = (
        await session.execute(
            select(func.count(), func.min(RateLimitEvent.created_at)).where(
                RateLimitEvent.key == key, RateLimitEvent.created_at > now - window
            )
        )
    ).one()
    if count >= limit:
        await session.commit()
        retry_after = max(1, math.ceil((oldest + window - now).total_seconds()))
        raise RateLimitedError(
            "Too many requests, please try again later",
            details={"retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )
    session.add(RateLimitEvent(key=key[:200], created_at=now))
    await session.commit()


async def delete_before(session: AsyncSession, cutoff: datetime) -> int:
    result = await session.execute(delete(RateLimitEvent).where(RateLimitEvent.created_at < cutoff))
    await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)


def client_ip(request: Request) -> str:
    """Caller IP. Behind the reverse proxy, run uvicorn with --proxy-headers so this is the
    real client address (only the proxy may set X-Forwarded-For)."""
    return request.client.host if request.client else "unknown"
