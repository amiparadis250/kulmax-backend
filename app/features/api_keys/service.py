"""Business rules for `api_keys`; the public interface of the feature. See docs/specs/api_keys.md.

One key per hardware provider (no sensor registry). Keys are shown once and stored hashed.
"""

import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthenticationError, NotFoundError
from app.core.security import hash_opaque_token
from app.core.time import utcnow
from app.features.api_keys import repository
from app.features.api_keys.models import ApiKey, ApiKeyMode
from app.features.api_keys.schemas import ApiKeyCreate

PREFIX_LENGTH = 13  # "kmx_live_" + 4 characters
TOUCH_EVERY = timedelta(minutes=1)


@dataclass(frozen=True)
class KeyContext:
    """Who is calling ingest: which key, and whether it is a test key (store nothing)."""

    key_id: uuid.UUID
    name: str
    is_test: bool


def _new_key(mode: ApiKeyMode) -> str:
    return f"kmx_{mode.value}_{secrets.token_urlsafe(24)}"


async def create_key(
    session: AsyncSession, data: ApiKeyCreate, created_by: uuid.UUID | None
) -> tuple[ApiKey, str]:
    """Returns the stored key and the key itself (shown once)."""
    key = _new_key(data.mode)
    row = ApiKey(
        name=data.name,
        mode=data.mode,
        prefix=key[:PREFIX_LENGTH],
        key_hash=hash_opaque_token(key),
        created_by=created_by,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row, key


async def list_keys(session: AsyncSession) -> Sequence[ApiKey]:
    return await repository.list_keys(session)


async def revoke(session: AsyncSession, key_id: uuid.UUID) -> ApiKey:
    row = await repository.get(session, key_id)
    if row is None:
        raise NotFoundError("API key not found")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        await session.commit()
        await session.refresh(row)
    return row


async def authenticate(session: AsyncSession, key: str | None) -> KeyContext:
    """The ingest check. Moves `last_used_at` (at most once a minute). No commit: the caller's
    transaction (ingest) commits it, or a test-key run commits it alone."""
    row = await repository.by_hash(session, hash_opaque_token(key)) if key else None
    if row is None or row.revoked_at is not None:
        raise AuthenticationError("Missing or invalid API key", code="invalid_api_key")
    now = utcnow()
    if row.last_used_at is None or now - row.last_used_at >= TOUCH_EVERY:
        row.last_used_at = now
    return KeyContext(key_id=row.id, name=row.name, is_test=row.mode == ApiKeyMode.TEST)
