"""Auth dependencies for the two audiences (ADR 0006).

Staff (`/api/v1/ops/...`): every route declares its allowed roles:

    @router.get("", dependencies=[Depends(require_roles(*ALL_ROLES))])
    # or, when the handler needs the user:
    user: CurrentUser = Depends(require_roles(Role.ADMIN))

Clients (`/api/v1/client/...`): every route depends on `get_current_client` and passes
`client.id` to the service, which filters every query by it (data isolation):

    client: CurrentClient = Depends(get_current_client)

A token issued for one audience is rejected (401) by the other's dependency.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AuthenticationError, PermissionDeniedError
from app.core.roles import Role
from app.core.security import decode_token

_staff_bearer = HTTPBearer(
    scheme_name="StaffBearer",
    auto_error=False,
    description="Staff access token from POST /api/v1/ops/auth/login",
)
_client_bearer = HTTPBearer(
    scheme_name="ClientBearer",
    auto_error=False,
    description="Client access token from POST /api/v1/client/auth/login",
)


# --- staff ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CurrentUser:
    """The authenticated staff user, as seen by every feature. Not an ORM object."""

    id: uuid.UUID
    email: str
    full_name: str
    role: Role


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_staff_bearer),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    # Imported here: users depends on core, and core reaches users only through its service.
    from app.features.users import service as users_service

    if credentials is None:
        raise AuthenticationError("Not authenticated")
    payload = decode_token(credentials.credentials, expected_type="access", audience="staff")
    user = await users_service.get_active_user(session, payload.subject_id)
    if user is None:
        raise AuthenticationError("User not found or inactive", code="invalid_token")
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


def require_roles(*roles: Role) -> Callable[..., Awaitable[CurrentUser]]:
    allowed = frozenset(roles)

    async def dependency(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in allowed:
            raise PermissionDeniedError("You do not have permission to do this")
        return user

    return dependency


# --- clients -------------------------------------------------------------------------------


@dataclass(frozen=True)
class CurrentClient:
    """The authenticated client. `id` is the only source of the client id on `/client` routes."""

    id: uuid.UUID
    email: str
    full_name: str
    email_verified: bool


async def get_current_client(
    credentials: HTTPAuthorizationCredentials | None = Depends(_client_bearer),
    session: AsyncSession = Depends(get_session),
) -> CurrentClient:
    from app.features.clients import service as clients_service

    if credentials is None:
        raise AuthenticationError("Not authenticated")
    payload = decode_token(credentials.credentials, expected_type="access", audience="client")
    client = await clients_service.get_active_client(session, payload.subject_id)
    if client is None:
        raise AuthenticationError("Account not found or inactive", code="invalid_token")
    return CurrentClient(
        id=client.id,
        email=client.email,
        full_name=client.full_name,
        email_verified=client.email_verified_at is not None,
    )


async def get_verified_client(client: CurrentClient = Depends(get_current_client)) -> CurrentClient:
    """Client routes past the "confirm your email" step (clients.md rule 3): orders, payments,
    messages, profile changes. 403 `email_not_verified` until the emailed code is entered."""
    if not client.email_verified:
        raise PermissionDeniedError(
            "Please confirm your email address first", code="email_not_verified"
        )
    return client
