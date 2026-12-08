"""sales: client name / phone, category (+ sale_categories), estimated distance

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-06 12:00:00

docs/specs/sales.md, "Client, category and distance".
"""
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEED = ("Fresh", "Frozen", "Chilled", "Dry")


def upgrade() -> None:
    """Upgrade schema."""
    categories = op.create_table('sale_categories',
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sale_categories'))
    )
    op.create_index('uq_sale_categories_name_lower', 'sale_categories', [sa.text('lower(name)')], unique=True)
    op.bulk_insert(categories, [{'id': uuid.uuid4(), 'name': name} for name in SEED])

    op.add_column('sales', sa.Column('client_name', sa.String(length=255), nullable=True))
    op.add_column('sales', sa.Column('client_phone', sa.String(length=30), nullable=True))
    op.add_column('sales', sa.Column('category_id', sa.Uuid(), nullable=True))
    op.add_column('sales', sa.Column('estimated_distance_km', sa.Numeric(precision=6, scale=1), nullable=True))
    op.create_index(op.f('ix_sales_category_id'), 'sales', ['category_id'], unique=False)
    op.create_foreign_key(op.f('fk_sales_category_id_sale_categories'), 'sales', 'sale_categories', ['category_id'], ['id'])
    op.create_check_constraint(op.f('ck_sales_distance_range'), 'sales', 'estimated_distance_km IS NULL OR (estimated_distance_km > 0 AND estimated_distance_km <= 5000)')
    # Payments on orders without a client account: show the order's client on the sale.
    op.execute(
        "UPDATE sales SET client_name = COALESCE(o.company_name, o.contact_name), "
        "client_phone = o.contact_phone FROM orders o "
        "WHERE sales.order_id = o.id AND sales.client_id IS NULL"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_sales_distance_range'), 'sales', type_='check')
    op.drop_constraint(op.f('fk_sales_category_id_sale_categories'), 'sales', type_='foreignkey')
    op.drop_index(op.f('ix_sales_category_id'), table_name='sales')
    op.drop_column('sales', 'estimated_distance_km')
    op.drop_column('sales', 'category_id')
    op.drop_column('sales', 'client_phone')
    op.drop_column('sales', 'client_name')
    op.drop_index('uq_sale_categories_name_lower', table_name='sale_categories')
    op.drop_table('sale_categories')
