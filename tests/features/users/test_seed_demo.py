import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.roles import Role
from app.features.clients import service as clients_service
from app.features.clients.models import Client
from app.features.users import cli
from app.features.users import service as users_service
from app.features.users.models import User

PASSWORD = "demo-password-1"


async def _seed(session: AsyncSession) -> None:
    for email, full_name, role in cli.DEMO_STAFF:
        await users_service.seed_demo_user(
            session, email=email, full_name=full_name, role=role, password=PASSWORD
        )
    for data in cli._demo_clients(PASSWORD):
        await clients_service.seed_demo_client(session, data)


async def test_seed_demo_creates_staff_per_role_and_verified_clients(
    session: AsyncSession, client: AsyncClient
) -> None:
    await _seed(session)

    roles = (
        await session.execute(select(User.role).where(User.email.like("%@demo.kulmax.rw")))
    ).scalars()
    assert sorted(roles) == sorted([Role.ADMIN, Role.STAFF, Role.ACCOUNTANT])
    clients = (await session.execute(select(Client))).scalars().all()
    assert {c.email for c in clients} == {"client@demo.kulmax.rw", "business@demo.kulmax.rw"}
    assert all(c.email_verified for c in clients)

    staff_login = await client.post(
        "/api/v1/ops/auth/login", json={"email": "staff@demo.kulmax.rw", "password": PASSWORD}
    )
    assert staff_login.status_code == 200
    client_login = await client.post(
        "/api/v1/client/auth/login",
        json={"email": "business@demo.kulmax.rw", "password": PASSWORD},
    )
    assert client_login.status_code == 200


async def test_seed_demo_is_idempotent_and_reactivates(session: AsyncSession) -> None:
    await _seed(session)
    dispatcher = (
        await session.execute(select(User).where(User.email == "staff@demo.kulmax.rw"))
    ).scalar_one()
    dispatcher.is_active = False
    await session.commit()

    await _seed(session)

    assert await session.scalar(select(func.count()).select_from(User)) == 3
    assert await session.scalar(select(func.count()).select_from(Client)) == 2
    await session.refresh(dispatcher)
    assert dispatcher.is_active is True


def test_seed_demo_is_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert cli.main(["seed-demo"]) == 1
