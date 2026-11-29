import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.security import create_token, hash_password
from app.core.time import utcnow
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
)
from app.features.clients.models import Client, ClientType

CLIENT_PASSWORD = "client-password-1"


class EventLog:
    def __init__(self) -> None:
        self.items: list[tuple[str, Any]] = []

    def of(self, name: str) -> list[Any]:
        return [payload for event, payload in self.items if event == name]

    def last(self, name: str) -> Any:
        found = self.of(name)
        assert found, f"no {name} event published"
        return found[-1]


@pytest.fixture
def published() -> Iterator[EventLog]:
    log = EventLog()
    handlers = []
    for name in (VERIFICATION_REQUESTED, PASSWORD_RESET_REQUESTED, SIGNUP_EXISTING_EMAIL):

        async def handler(payload: Any, _name: str = name) -> None:
            log.items.append((_name, payload))

        events.subscribe(name)(handler)
        handlers.append((name, handler))
    yield log
    for name, handler in handlers:
        events.unsubscribe(name, handler)


MakeClient = Callable[..., Awaitable[Client]]


@pytest.fixture
def make_client(session: AsyncSession) -> MakeClient:
    async def _make(
        *,
        email: str | None = None,
        client_type: ClientType = ClientType.INDIVIDUAL,
        company_name: str | None = None,
        full_name: str = "Alice Uwase",
        verified: bool = True,
        active: bool = True,
        password: str = CLIENT_PASSWORD,
    ) -> Client:
        client = Client(
            type=client_type,
            full_name=full_name,
            company_name=company_name if client_type == ClientType.BUSINESS else None,
            phone="+250788123456",
            email=email or f"client-{uuid.uuid4().hex[:8]}@kulmax.rw",
            password_hash=hash_password(password),
            email_verified_at=utcnow() if verified else None,
            is_active=active,
        )
        session.add(client)
        await session.commit()
        return client

    return _make


def client_headers(client: Client) -> dict[str, str]:
    token, _ = create_token(client.id, "access", audience="client")
    return {"Authorization": f"Bearer {token}"}


async def login_client(
    http: AsyncClient, email: str, password: str = CLIENT_PASSWORD
) -> dict[str, Any]:
    response = await http.post(
        "/api/v1/client/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body
