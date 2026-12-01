"""add owner role

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29 18:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `op.f()` keeps the name as written: it is already the full name from the naming convention.
CONSTRAINT = "ck_users_user_role"


def upgrade() -> None:
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT),
        "users",
        "role IN ('admin', 'manager', 'staff', 'accountant', 'owner')",
    )


def downgrade() -> None:
    # Fails while owner users exist: change their role first.
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT), "users", "role IN ('admin', 'manager', 'staff', 'accountant')"
    )
