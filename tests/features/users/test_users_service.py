"""Rules that cannot be reached through the API alone are tested at the service level."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, ConflictError, NotFoundError
from app.core.roles import Role
from app.features.users import service
from app.features.users.models import User
from app.features.users.schemas import UserUpdate
from tests.conftest import MakeUser


def _actor(user: User) -> CurrentUser:
    return CurrentUser(id=user.id, email=user.email, full_name=user.full_name, role=user.role)


async def test_last_active_admin_cannot_be_demoted(
    session: AsyncSession, admin: User, staff: User
) -> None:
    with pytest.raises(BusinessRuleError) as exc_info:
        await service.update_user(
            session, admin.id, UserUpdate(role=Role.STAFF), actor=_actor(staff)
        )
    assert exc_info.value.code == "last_admin"


async def test_last_active_admin_cannot_be_deactivated(
    session: AsyncSession, admin: User, staff: User
) -> None:
    with pytest.raises(BusinessRuleError) as exc_info:
        await service.update_user(
            session, admin.id, UserUpdate(is_active=False), actor=_actor(staff)
        )
    assert exc_info.value.code == "last_admin"


async def test_inactive_admins_do_not_count_as_remaining(
    session: AsyncSession, admin: User, staff: User, make_user: MakeUser
) -> None:
    await make_user(Role.ADMIN, is_active=False)
    with pytest.raises(BusinessRuleError):
        await service.update_user(
            session, admin.id, UserUpdate(is_active=False), actor=_actor(staff)
        )


async def test_seed_admin_creates_admin_once(session: AsyncSession) -> None:
    user, created = await service.seed_admin(
        session, email="Boss@Kulmax.rw", full_name="Boss", password="a-strong-password"
    )
    assert created is True
    assert user.role == Role.ADMIN
    assert user.email == "boss@kulmax.rw"
    assert user.is_active is True

    again, created_again = await service.seed_admin(
        session, email="boss@kulmax.rw", full_name="Someone Else", password="another-password"
    )
    assert created_again is False
    assert again.id == user.id
    assert again.full_name == "Boss"


async def test_seed_admin_does_not_change_an_existing_non_admin(
    session: AsyncSession, staff: User
) -> None:
    user, created = await service.seed_admin(
        session, email=staff.email, full_name="X", password="a-strong-password"
    )
    assert created is False
    assert user.role == Role.STAFF


async def test_seed_user_creates_any_role_once(session: AsyncSession) -> None:
    user, created = await service.seed_user(
        session,
        email="Dispatch@Kulmax.rw",
        full_name="Jean Dispatcher",
        role=Role.STAFF,
        password="dispatch-pass-1",
        phone="0788123456",
    )
    assert created is True
    assert (user.email, user.role, user.phone, user.is_active) == (
        "dispatch@kulmax.rw",
        Role.STAFF,
        "0788123456",
        True,
    )

    again, created_again = await service.seed_user(
        session,
        email="dispatch@kulmax.rw",
        full_name="Someone Else",
        role=Role.ADMIN,
        password="other-pass-123",
    )
    assert created_again is False
    assert (again.id, again.role, again.full_name) == (user.id, Role.STAFF, "Jean Dispatcher")


async def test_change_email_keeps_the_account(session: AsyncSession, make_user: MakeUser) -> None:
    user = await make_user(Role.ACCOUNTANT, email="ernest@kulmax.rw")
    await make_user(Role.STAFF, email="taken@kulmax.com")

    moved = await service.change_email(session, "Ernest@Kulmax.rw", "Ernest@Kulmax.com")

    assert (moved.id, moved.email, moved.role) == (user.id, "ernest@kulmax.com", Role.ACCOUNTANT)
    with pytest.raises(ConflictError):
        await service.change_email(session, "ernest@kulmax.com", "taken@kulmax.com")
    with pytest.raises(NotFoundError):
        await service.change_email(session, "nobody@kulmax.rw", "x@kulmax.com")
