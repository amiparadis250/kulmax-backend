"""add accountant role

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29 15:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `op.f()` keeps the name as written: it is already the full name from the naming convention.
CONSTRAINT = "ck_users_user_role"


def upgrade() -> None:
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT), "users", "role IN ('admin', 'manager', 'staff', 'accountant')"
    )


def downgrade() -> None:
    # Fails while accountant users exist: change their role first.
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "users", "role IN ('admin', 'manager', 'staff')")
