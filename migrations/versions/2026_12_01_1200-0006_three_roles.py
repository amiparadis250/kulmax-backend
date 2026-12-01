"""keep three roles: admin, staff, accountant (drop manager and owner)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01 12:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `op.f()` keeps the name as written: it is already the full name from the naming convention.
CONSTRAINT = "ck_users_user_role"


def upgrade() -> None:
    # ADR 0009: the admin runs the business, so existing managers and owners become admins.
    op.execute("UPDATE users SET role = 'admin' WHERE role IN ('manager', 'owner')")
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "users", "role IN ('admin', 'staff', 'accountant')")


def downgrade() -> None:
    # Widens the constraint again; users moved to admin stay admins.
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT),
        "users",
        "role IN ('admin', 'manager', 'staff', 'accountant', 'owner')",
    )
