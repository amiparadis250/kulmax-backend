"""vehicle capacity

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05 09:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('vehicles', sa.Column('capacity_kg', sa.Integer(), nullable=True))
    op.create_check_constraint(op.f('ck_vehicles_capacity_kg_positive'), 'vehicles', 'capacity_kg > 0')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_vehicles_capacity_kg_positive'), 'vehicles', type_='check')
    op.drop_column('vehicles', 'capacity_kg')
