"""Remove the sample data from a database: `python tasks.py remove-sample [--apply]`.

Deletes exactly what `tasks.py seed-sample` (app/sample_data.py) creates, recognised by its marks:
emails ending `@sample.kulmax.rw`, plates `RAS 901 S`…`RAS 905 S`, the "Sample gateway" API key,
and everything attached to those (their orders, payments, messages, readings, incidents,
notifications, inquiries). Real records are never touched; a real record that only *mentions*
a sample user (e.g. "acknowledged by Sample Admin") keeps its data and loses that link.

Without `--apply` it only counts (a dry run): what would be deleted, and what stays. With
`--apply` it deletes everything in one transaction: all of it, or nothing if anything fails.

    python tasks.py remove-sample            # dry run: look first
    python tasks.py remove-sample --apply    # delete
"""

import argparse
import asyncio
import sys
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.db import get_engine

SAMPLE_EMAIL = "%@sample.kulmax.rw"
SAMPLE_PLATES = ("RAS901S", "RAS902S", "RAS903S", "RAS904S", "RAS905S")
SAMPLE_API_KEY = "Sample gateway"

# Kept tables shown in the "what stays" summary.
SUMMARY = ("users", "clients", "vehicles", "orders", "sales", "inquiries", "incidents")


async def _ids(conn: AsyncConnection, sql: str, **params: Any) -> list[uuid.UUID]:
    return [row[0] for row in (await conn.execute(text(sql), params)).all()]


async def _table_exists(conn: AsyncConnection, name: str) -> bool:
    found = await conn.scalar(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{name}"})
    return bool(found)


async def find(conn: AsyncConnection) -> dict[str, list[uuid.UUID]]:
    """The ids of every sample row, per table."""
    users = await _ids(conn, "SELECT id FROM users WHERE email LIKE :e", e=SAMPLE_EMAIL)
    clients = await _ids(conn, "SELECT id FROM clients WHERE email LIKE :e", e=SAMPLE_EMAIL)
    vehicles = await _ids(
        conn,
        "SELECT id FROM vehicles WHERE upper(replace(plate, ' ', '')) = ANY(:p)",
        p=list(SAMPLE_PLATES),
    )
    orders = await _ids(
        conn,
        """SELECT id FROM orders WHERE client_id = ANY(:c) OR created_by_staff_id = ANY(:u)
           OR vehicle_id = ANY(:v) OR contact_name LIKE 'Sample %'""",
        c=clients,
        u=users,
        v=vehicles,
    )
    sales = await _ids(
        conn,
        """SELECT id FROM sales WHERE order_id = ANY(:o) OR recorded_by = ANY(:u)
           OR client_id = ANY(:c) OR vehicle_id = ANY(:v) OR payment_reference LIKE 'SAMPLE-%'""",
        o=orders,
        u=users,
        c=clients,
        v=vehicles,
    )
    incidents = await _ids(
        conn,
        "SELECT id FROM incidents WHERE vehicle_id = ANY(:v) OR order_id = ANY(:o)",
        v=vehicles,
        o=orders,
    )
    readings = await _ids(
        conn,
        "SELECT id FROM readings WHERE vehicle_id = ANY(:v) OR order_id = ANY(:o)",
        v=vehicles,
        o=orders,
    )
    notifications = await _ids(
        conn,
        """SELECT id FROM notifications WHERE incident_id = ANY(:i) OR order_id = ANY(:o)
           OR recipient_user_id = ANY(:u) OR recipient_client_id = ANY(:c)""",
        i=incidents,
        o=orders,
        u=users,
        c=clients,
    )
    inquiries = await _ids(conn, "SELECT id FROM inquiries WHERE email LIKE :e", e=SAMPLE_EMAIL)
    api_keys = await _ids(conn, "SELECT id FROM api_keys WHERE name = :n", n=SAMPLE_API_KEY)
    return {
        "notifications": notifications,
        "incidents": incidents,
        "readings": readings,
        "sales": sales,
        "orders": orders,
        "vehicles": vehicles,
        "clients": clients,
        "inquiries": inquiries,
        "api_keys": api_keys,
        "users": users,
    }


async def delete(conn: AsyncConnection, found: dict[str, list[uuid.UUID]]) -> None:
    """Delete the sample rows, children first. Runs inside the caller's transaction."""
    users, vehicles = list(found["users"]), list(found["vehicles"])

    async def run(sql: str, **params: Any) -> None:
        await conn.execute(text(sql), params)

    # Real rows that only point at a sample user keep their data, without that link.
    await run(
        "UPDATE incidents SET acknowledged_by = NULL WHERE acknowledged_by = ANY(:u)", u=users
    )
    await run("UPDATE incidents SET resolved_by = NULL WHERE resolved_by = ANY(:u)", u=users)
    await run("UPDATE inquiries SET handled_by = NULL WHERE handled_by = ANY(:u)", u=users)
    await run("UPDATE sales SET edited_by = NULL WHERE edited_by = ANY(:u)", u=users)
    await run("UPDATE api_keys SET created_by = NULL WHERE created_by = ANY(:u)", u=users)
    await run("DELETE FROM order_messages WHERE sender_staff_id = ANY(:u)", u=users)

    await run("DELETE FROM notifications WHERE id = ANY(:x)", x=list(found["notifications"]))
    await run("DELETE FROM incidents WHERE id = ANY(:x)", x=list(found["incidents"]))
    await run("DELETE FROM readings WHERE id = ANY(:x)", x=list(found["readings"]))
    for table in ("positions", "vehicle_positions"):
        if await _table_exists(conn, table):
            await run(f"DELETE FROM {table} WHERE vehicle_id = ANY(:v)", v=vehicles)  # noqa: S608
    await run("DELETE FROM sales WHERE id = ANY(:x)", x=list(found["sales"]))
    # order_lines, order_messages and order notifications go with their order (ON DELETE CASCADE)
    await run("DELETE FROM orders WHERE id = ANY(:x)", x=list(found["orders"]))
    await run("DELETE FROM vehicles WHERE id = ANY(:x)", x=vehicles)
    # client tokens go with the client (ON DELETE CASCADE)
    await run("DELETE FROM clients WHERE id = ANY(:x)", x=list(found["clients"]))
    await run("DELETE FROM inquiries WHERE id = ANY(:x)", x=list(found["inquiries"]))
    await run("DELETE FROM api_keys WHERE id = ANY(:x)", x=list(found["api_keys"]))
    await run("DELETE FROM users WHERE id = ANY(:x)", x=users)


async def _counts(conn: AsyncConnection) -> dict[str, int]:
    return {t: int(await conn.scalar(text(f"SELECT count(*) FROM {t}")) or 0) for t in SUMMARY}  # noqa: S608


async def run(apply: bool) -> int:
    engine = get_engine()
    async with engine.connect() as conn:
        found = await find(conn)
        before = await _counts(conn)
        total = sum(len(ids) for ids in found.values())
        print("Sample data found (would be deleted):")
        for table, ids in found.items():
            print(f"  {table:<14} {len(ids)}")
        print("\nStays after the clean-up (everything not marked sample):")
        for table in SUMMARY:
            print(f"  {table:<14} {before[table] - len(found.get(table, []))}")
        if total == 0:
            print("\nNo sample data: nothing to do.")
        elif not apply:
            print("\nDry run: nothing was deleted. Run again with --apply to delete it.")
        else:
            # Same transaction as the lookups above: commit all of it, or roll back on error.
            await delete(conn, found)
            await conn.commit()
            print(f"\nDeleted {total} sample rows.")
    await engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="remove-sample", description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true", help="Delete (default: only count)")
    args = parser.parse_args(argv)
    return asyncio.run(run(args.apply))


if __name__ == "__main__":
    sys.exit(main())
