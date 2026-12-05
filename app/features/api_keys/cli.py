"""Command line for API keys (the first key, before the admin screen exists).

    uv run python tasks.py create-api-key --name "Hardware company" --mode test

Prints the key once. Store it safely and hand it over through a one-time link or by phone.
"""

import argparse
import asyncio
import sys

from pydantic import ValidationError

from app.core.db import get_engine, get_session_factory
from app.features.api_keys import service
from app.features.api_keys.models import ApiKeyMode
from app.features.api_keys.schemas import ApiKeyCreate


async def _create(name: str, mode: str) -> int:
    try:
        data = ApiKeyCreate(name=name, mode=ApiKeyMode(mode))
        async with get_session_factory()() as session:
            row, key = await service.create_key(session, data, None)
    except ValidationError as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 1
    finally:
        await get_engine().dispose()
    print(f"Created {row.mode.value} key '{row.name}' ({row.id})")
    print(f"Key (shown once): {key}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="api_keys")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="Create an API key for the hardware gateway")
    create.add_argument("--name", required=True)
    create.add_argument("--mode", choices=[m.value for m in ApiKeyMode], default="test")
    args = parser.parse_args(argv)
    return asyncio.run(_create(args.name, args.mode))


if __name__ == "__main__":
    sys.exit(main())
