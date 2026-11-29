from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core.errors import RateLimitedError, register_error_handlers
from app.core.rate_limit import RateLimitEvent
from app.core.time import utcnow

WINDOW = timedelta(minutes=1)


async def test_allows_up_to_the_limit_then_refuses(session: AsyncSession) -> None:
    for _ in range(3):
        await rate_limit.hit(session, "k", limit=3, window=WINDOW)

    with pytest.raises(RateLimitedError) as exc_info:
        await rate_limit.hit(session, "k", limit=3, window=WINDOW)

    error = exc_info.value
    assert error.status_code == 429
    assert error.code == "rate_limited"
    assert 1 <= int(error.headers["Retry-After"]) <= 60
    assert error.details["retry_after_seconds"] == int(error.headers["Retry-After"])


async def test_refused_calls_are_not_recorded(session: AsyncSession) -> None:
    await rate_limit.hit(session, "k", limit=1, window=WINDOW)
    for _ in range(3):
        with pytest.raises(RateLimitedError):
            await rate_limit.hit(session, "k", limit=1, window=WINDOW)

    count = await session.scalar(select(func.count()).where(RateLimitEvent.key == "k"))
    assert count == 1


async def test_keys_are_independent(session: AsyncSession) -> None:
    await rate_limit.hit(session, "a", limit=1, window=WINDOW)
    await rate_limit.hit(session, "b", limit=1, window=WINDOW)  # does not raise


async def test_hits_outside_the_window_do_not_count(session: AsyncSession) -> None:
    session.add(RateLimitEvent(key="k", created_at=utcnow() - 2 * WINDOW))
    session.add(RateLimitEvent(key="k", created_at=utcnow() - 2 * WINDOW))
    await session.commit()

    await rate_limit.hit(session, "k", limit=1, window=WINDOW)  # does not raise


async def test_delete_before_removes_old_rows(session: AsyncSession) -> None:
    session.add(RateLimitEvent(key="old", created_at=utcnow() - timedelta(days=2)))
    await session.commit()
    await rate_limit.hit(session, "new", limit=5, window=WINDOW)

    deleted = await rate_limit.delete_before(session, utcnow() - timedelta(days=1))

    assert deleted == 1
    keys = (await session.scalars(select(RateLimitEvent.key))).all()
    assert keys == ["new"]


async def test_429_response_has_error_shape_and_retry_after_header() -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/limited")
    async def limited() -> None:
        raise RateLimitedError("Too many", headers={"Retry-After": "42"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/limited")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "42"
    assert response.json()["error"]["code"] == "rate_limited"
