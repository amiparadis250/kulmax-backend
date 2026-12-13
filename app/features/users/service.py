"""Business rules for users. This module is the public interface of the `users` feature:
other features (and `core.auth`) call these functions, never the repository.

Services own the transaction: write operations commit before returning.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, ConflictError, NotFoundError
from app.core.pagination import PageParams
from app.core.roles import Role
from app.core.security import hash_password, verify_password
from app.core.time import utcnow
from app.features.users import repository
from app.features.users.models import User
from app.features.users.schemas import UserCreate, UserUpdate


def _normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await repository.get_by_id(session, user_id)
    if user is None:
        raise NotFoundError("User not found", details={"user_id": str(user_id)})
    return user


async def get_active_user(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    user = await repository.get_by_id(session, user_id)
    return user if user is not None and user.is_active else None


async def find_by_email(session: AsyncSession, email: str) -> User | None:
    return await repository.get_by_email(session, _normalize_email(email))


async def change_email(session: AsyncSession, old: str, new: str) -> User:
    """Give an account a new login email (`tasks.py change-email`); everything else stays."""
    user = await repository.get_by_email(session, _normalize_email(old))
    if user is None:
        raise NotFoundError(f"No user with the email {old}")
    new_email = _normalize_email(new)
    if new_email != user.email and await repository.get_by_email(session, new_email):
        raise ConflictError("A user with this email already exists", code="email_taken")
    user.email = new_email
    await session.commit()
    await session.refresh(user)
    return user


async def names_by_ids(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Full names for showing "done by" columns in other features (missing ids are left out)."""
    if not user_ids:
        return {}
    return {user.id: user.full_name for user in await repository.get_many(session, user_ids)}


async def alert_recipients(session: AsyncSession) -> list[User]:
    """Who gets staff WhatsApp alerts: active admins and dispatchers with a phone
    (notifications.md, Phase 6a)."""
    users, _ = await repository.list_users(
        session, offset=0, limit=500, role=None, is_active=True, search=None
    )
    return [u for u in users if u.phone and u.role in (Role.ADMIN, Role.STAFF)]


async def list_users(
    session: AsyncSession,
    params: PageParams,
    *,
    role: Role | None = None,
    is_active: bool | None = None,
    search: str | None = None,
) -> tuple[Sequence[User], int]:
    return await repository.list_users(
        session,
        offset=params.offset,
        limit=params.limit,
        role=role,
        is_active=is_active,
        search=search,
    )


async def create_user(session: AsyncSession, data: UserCreate) -> User:
    email = _normalize_email(data.email)
    if await repository.get_by_email(session, email) is not None:
        raise ConflictError("A user with this email already exists", code="email_taken")
    user = User(
        email=email,
        full_name=data.full_name.strip(),
        phone=data.phone,
        role=data.role,
        password_hash=hash_password(data.password),
        is_active=True,
    )
    repository.add(session, user)
    await session.commit()
    await session.refresh(user)
    return user


async def update_user(
    session: AsyncSession, user_id: uuid.UUID, data: UserUpdate, *, actor: CurrentUser
) -> User:
    user = await get_user(session, user_id)
    changes = data.model_dump(exclude_unset=True)

    is_self = user.id == actor.id
    if is_self and changes.get("is_active") is False:
        raise BusinessRuleError("You cannot deactivate your own account", code="cannot_modify_self")
    if is_self and "role" in changes and changes["role"] != user.role:
        raise BusinessRuleError("You cannot change your own role", code="cannot_modify_self")

    loses_admin = (
        user.role == Role.ADMIN
        and user.is_active
        and (
            ("role" in changes and changes["role"] != Role.ADMIN)
            or changes.get("is_active") is False
        )
    )
    if loses_admin and await repository.count_active_admins(session) <= 1:
        raise BusinessRuleError("There must always be at least one active admin", code="last_admin")

    if "password" in changes:
        user.password_hash = hash_password(changes.pop("password"))
    if "full_name" in changes:
        changes["full_name"] = changes["full_name"].strip()
    for field, value in changes.items():
        setattr(user, field, value)

    await session.commit()
    await session.refresh(user)
    return user


async def authenticate(session: AsyncSession, email: str, password: str) -> User | None:
    """Return the user if the credentials are valid and the account is active, else None.
    Records `last_login_at` on success."""
    user = await repository.get_by_email(session, _normalize_email(email))
    if not verify_password(password, user.password_hash if user else None):
        return None
    if user is None or not user.is_active:
        return None
    user.last_login_at = utcnow()
    await session.commit()
    await session.refresh(user)
    return user


async def seed_demo_user(
    session: AsyncSession, *, email: str, full_name: str, role: Role, password: str
) -> User:
    """Development only (`tasks.py seed-demo`): create the user, or reset an existing one to this
    role and password and re-activate it."""
    existing = await repository.get_by_email(session, _normalize_email(email))
    if existing is None:
        return await create_user(
            session, UserCreate(email=email, full_name=full_name, role=role, password=password)
        )
    existing.full_name = full_name
    existing.role = role
    existing.password_hash = hash_password(password)
    existing.is_active = True
    await session.commit()
    return existing


async def seed_admin(
    session: AsyncSession, *, email: str, full_name: str, password: str
) -> tuple[User, bool]:
    """Create the first admin. Idempotent: if the email exists, returns (user, False) unchanged."""
    return await seed_user(
        session, email=email, full_name=full_name, role=Role.ADMIN, password=password
    )


async def seed_user(
    session: AsyncSession,
    *,
    email: str,
    full_name: str,
    role: Role,
    password: str,
    phone: str | None = None,
) -> tuple[User, bool]:
    """Create a staff account from the command line (`tasks.py seed-user`). Idempotent: if the
    email exists, returns (user, False) and changes nothing."""
    existing = await repository.get_by_email(session, _normalize_email(email))
    if existing is not None:
        return existing, False
    user = await create_user(
        session,
        UserCreate(email=email, full_name=full_name, phone=phone, role=role, password=password),
    )
    return user, True
