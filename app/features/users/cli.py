"""Command line for the users feature.

    uv run python tasks.py seed-admin --email admin@kulmax.rw --full-name "Admin"
    uv run python tasks.py seed-demo            # development only

seed-admin: the password comes from --password, else SEED_ADMIN_PASSWORD (env or .env), else a
prompt. seed-demo: one staff user per role and two verified clients, all with
SEED_DEMO_PASSWORD (auth.md "Commands"); refused when APP_ENV=production.
"""

import argparse
import asyncio
import getpass
import sys

from pydantic import ValidationError

from app.core.config import get_settings
from app.core.db import get_engine, get_session_factory
from app.core.roles import Role
from app.features.clients import service as clients_service
from app.features.clients.models import BusinessCategory, ClientType, TransportNeeded
from app.features.clients.schemas import SignupIn
from app.features.users import service

DEMO_STAFF = (
    ("admin@demo.kulmax.rw", "Demo Admin", Role.ADMIN),
    ("staff@demo.kulmax.rw", "Demo Dispatcher", Role.STAFF),
    ("accountant@demo.kulmax.rw", "Demo Accountant", Role.ACCOUNTANT),
)


def _demo_clients(password: str) -> list[SignupIn]:
    return [
        SignupIn(
            type=ClientType.INDIVIDUAL,
            full_name="Demo Client",
            phone="+250788000101",
            email="client@demo.kulmax.rw",
            password=password,
            address="Kigali, KG 11 Ave",
            transport_needed=TransportNeeded.PARCEL_DELIVERY,
        ),
        SignupIn(
            type=ClientType.BUSINESS,
            full_name="Demo Buyer",
            company_name="Demo Fresh Foods Ltd",
            phone="+250788000102",
            email="business@demo.kulmax.rw",
            password=password,
            address="Kigali, Kicukiro",
            business_category=BusinessCategory.FOOD_BEVERAGE,
            tin_number="100000001",
            transport_needed=TransportNeeded.REFRIGERATED,
        ),
    ]


async def _seed_admin(email: str, full_name: str, password: str) -> int:
    try:
        async with get_session_factory()() as session:
            user, created = await service.seed_admin(
                session, email=email, full_name=full_name, password=password
            )
    except ValidationError as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 1
    finally:
        await get_engine().dispose()
    if created:
        print(f"Created admin {user.email} ({user.id})")
    else:
        print(f"User {user.email} already exists (role: {user.role}); nothing changed")
    return 0


async def _seed_demo(password: str) -> int:
    try:
        async with get_session_factory()() as session:
            for email, full_name, role in DEMO_STAFF:
                await service.seed_demo_user(
                    session, email=email, full_name=full_name, role=role, password=password
                )
                print(f"Staff   {role.value:<11} {email}")
            for data in _demo_clients(password):
                await clients_service.seed_demo_client(session, data)
                print(f"Client  {data.type.value:<11} {data.email}")
    except ValidationError as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 1
    finally:
        await get_engine().dispose()
    print("Demo accounts ready (password: SEED_DEMO_PASSWORD).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="users")
    sub = parser.add_subparsers(dest="command", required=True)
    seed = sub.add_parser("seed-admin", help="Create the first admin user (idempotent)")
    seed.add_argument("--email", required=True)
    seed.add_argument("--full-name", required=True)
    seed.add_argument("--password", help="Prefer SEED_ADMIN_PASSWORD or the prompt")
    sub.add_parser("seed-demo", help="Development only: demo staff per role + demo clients")
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "seed-demo":
        if settings.app_env == "production":
            print("seed-demo is refused in production.", file=sys.stderr)
            return 1
        if len(settings.seed_demo_password) < 8:
            print("Set SEED_DEMO_PASSWORD (8+ characters) in .env first.", file=sys.stderr)
            return 1
        return asyncio.run(_seed_demo(settings.seed_demo_password))

    password = args.password or settings.seed_admin_password
    if not password:
        password = getpass.getpass("Admin password (min 8 chars): ")
    return asyncio.run(_seed_admin(args.email, args.full_name, password))


if __name__ == "__main__":
    sys.exit(main())
