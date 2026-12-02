"""clients: business_category, tin_number, transport_needed (portal signup fields)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Full names from the naming convention (`ck_<table>_<name>`), so `op.f()` keeps them as written.
CATEGORY = "ck_clients_business_category"
TRANSPORT = "ck_clients_transport_needed"
BUSINESS_ONLY = "ck_clients_business_fields_only_for_business"


def upgrade() -> None:
    op.add_column("clients", sa.Column("business_category", sa.String(length=20), nullable=True))
    op.add_column("clients", sa.Column("tin_number", sa.String(length=9), nullable=True))
    op.add_column("clients", sa.Column("transport_needed", sa.String(length=20), nullable=True))
    op.create_check_constraint(
        op.f(CATEGORY),
        "clients",
        "business_category IN ('agriculture', 'hospitality', 'food_beverage', 'retail', 'other')",
    )
    op.create_check_constraint(
        op.f(TRANSPORT),
        "clients",
        "transport_needed IN ('refrigerated', 'fresh_produce', 'food_delivery',"
        " 'parcel_delivery', 'other')",
    )
    op.create_check_constraint(
        op.f(BUSINESS_ONLY),
        "clients",
        "type = 'business' OR (business_category IS NULL AND tin_number IS NULL)",
    )


def downgrade() -> None:
    for name in (BUSINESS_ONLY, TRANSPORT, CATEGORY):
        op.drop_constraint(op.f(name), "clients", type_="check")
    op.drop_column("clients", "transport_needed")
    op.drop_column("clients", "tin_number")
    op.drop_column("clients", "business_category")
