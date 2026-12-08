"""DB queries for clients. Only `clients.service` may import this module."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.clients.models import (
    ActionPurpose,
    Client,
    ClientActionToken,
    ClientRefreshToken,
    ClientType,
)

# --- clients -------------------------------------------------------------------------------


async def get_by_id(session: AsyncSession, client_id: uuid.UUID) -> Client | None:
    return await session.get(Client, client_id)


async def get_by_ids(session: AsyncSession, ids: set[uuid.UUID]) -> Sequence[Client]:
    result = await session.execute(select(Client).where(Client.id.in_(ids)))
    return result.scalars().all()


async def get_by_email(session: AsyncSession, email: str) -> Client | None:
    result = await session.execute(select(Client).where(Client.email == email))
    return result.scalar_one_or_none()


async def list_clients(
    session: AsyncSession,
    *,
    offset: int,
    limit: int,
    search: str | None = None,
    client_type: ClientType | None = None,
    is_active: bool | None = None,
    email_verified: bool | None = None,
) -> tuple[Sequence[Client], int]:
    query = select(Client)
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(
            or_(
                Client.full_name.ilike(pattern),
                Client.company_name.ilike(pattern),
                Client.email.ilike(pattern),
                Client.phone.ilike(pattern),
            )
        )
    if client_type is not None:
        query = query.where(Client.type == client_type)
    if is_active is not None:
        query = query.where(Client.is_active == is_active)
    if email_verified is not None:
        query = query.where(
            Client.email_verified_at.is_not(None)
            if email_verified
            else Client.email_verified_at.is_(None)
        )
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    result = await session.execute(
        query.order_by(Client.created_at.desc(), Client.id).offset(offset).limit(limit)
    )
    return result.scalars().all(), total or 0


# --- refresh tokens ------------------------------------------------------------------------


async def get_refresh_token_for_update(
    session: AsyncSession, token_hash: str
) -> ClientRefreshToken | None:
    result = await session.execute(
        select(ClientRefreshToken)
        .where(ClientRefreshToken.token_hash == token_hash)
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def revoke_refresh_family(session: AsyncSession, family_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(ClientRefreshToken)
        .where(ClientRefreshToken.family_id == family_id, ClientRefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def revoke_all_refresh_tokens(
    session: AsyncSession, client_id: uuid.UUID, now: datetime
) -> None:
    await session.execute(
        update(ClientRefreshToken)
        .where(ClientRefreshToken.client_id == client_id, ClientRefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


# --- action tokens -------------------------------------------------------------------------


async def get_action_token_for_update(
    session: AsyncSession, token_hash: str, purpose: ActionPurpose
) -> ClientActionToken | None:
    result = await session.execute(
        select(ClientActionToken)
        .where(ClientActionToken.token_hash == token_hash, ClientActionToken.purpose == purpose)
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def active_verify_code(
    session: AsyncSession, client_id: uuid.UUID, now: datetime
) -> ClientActionToken | None:
    """The client's current signup verification code (the newest unused, unexpired one)."""
    result = await session.execute(
        select(ClientActionToken)
        .where(
            ClientActionToken.client_id == client_id,
            ClientActionToken.purpose == ActionPurpose.VERIFY_EMAIL,
            ClientActionToken.new_email.is_(None),
            ClientActionToken.used_at.is_(None),
            ClientActionToken.expires_at > now,
        )
        .order_by(ClientActionToken.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def invalidate_unused_action_tokens(
    session: AsyncSession, client_id: uuid.UUID, purpose: ActionPurpose, now: datetime
) -> None:
    await session.execute(
        update(ClientActionToken)
        .where(
            ClientActionToken.client_id == client_id,
            ClientActionToken.purpose == purpose,
            ClientActionToken.used_at.is_(None),
        )
        .values(used_at=now)
    )


# --- cleanup -------------------------------------------------------------------------------


async def delete_stale_tokens(
    session: AsyncSession, *, action_before: datetime, refresh_before: datetime
) -> None:
    await session.execute(
        delete(ClientActionToken).where(
            or_(
                ClientActionToken.expires_at < action_before, ClientActionToken.used_at.is_not(None)
            )
        )
    )
    await session.execute(
        delete(ClientRefreshToken).where(ClientRefreshToken.expires_at < refresh_before)
    )
