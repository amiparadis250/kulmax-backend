"""finance: money accounts (+ funds added / withdrawn), expense categories, expenses and
payables + payments, transfers; sales.account_id

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-14 09:21:39.903803

docs/specs/finance.md.
"""
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CATEGORIES = (
    "Fuel",
    "Repairs and maintenance",
    "Tyres",
    "Tolls and parking",
    "Driver allowances",
    "Salaries",
    "Insurance",
    "Government and taxes",
    "Rent and utilities",
    "Communication",
    "Refrigeration servicing",
    "Office and admin",
    "Other",
)


def upgrade() -> None:
    """Upgrade schema."""
    categories = op.create_table('expense_categories',
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_expense_categories'))
    )
    op.create_index('uq_expense_categories_name_lower', 'expense_categories', [sa.literal_column('lower(name)')], unique=True)
    op.bulk_insert(categories, [{'id': uuid.uuid4(), 'name': name} for name in CATEGORIES])
    op.create_table('money_accounts',
    sa.Column('code', sa.String(length=20), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('category', sa.Enum('cash', 'mobile_money', 'digital_wallet', 'bank', name='account_category', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('account_type', sa.Enum('cash', 'mobile_money', 'bank_transfer', 'cheque', 'other', name='account_type', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('opening_balance', sa.Numeric(precision=14, scale=2), server_default='0', nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_money_accounts'))
    )
    op.create_index('uq_money_accounts_code_lower', 'money_accounts', [sa.literal_column('lower(code)')], unique=True)
    op.create_index('uq_money_accounts_name_lower', 'money_accounts', [sa.literal_column('lower(name)')], unique=True)
    op.create_table('account_adjustments',
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('adjustment_date', sa.Date(), nullable=False),
    sa.Column('direction', sa.Enum('add', 'withdraw', name='funds_direction', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('recorded_by', sa.Uuid(), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.Uuid(), nullable=True),
    sa.Column('cancel_reason', sa.String(length=500), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount > 0', name=op.f('ck_account_adjustments_amount_positive')),
    sa.ForeignKeyConstraint(['account_id'], ['money_accounts.id'], name=op.f('fk_account_adjustments_account_id_money_accounts')),
    sa.ForeignKeyConstraint(['cancelled_by'], ['users.id'], name=op.f('fk_account_adjustments_cancelled_by_users')),
    sa.ForeignKeyConstraint(['recorded_by'], ['users.id'], name=op.f('fk_account_adjustments_recorded_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_account_adjustments'))
    )
    op.create_index(op.f('ix_account_adjustments_account_id'), 'account_adjustments', ['account_id'], unique=False)
    op.create_index(op.f('ix_account_adjustments_adjustment_date'), 'account_adjustments', ['adjustment_date'], unique=False)
    op.create_table('account_transfers',
    sa.Column('transfer_date', sa.Date(), nullable=False),
    sa.Column('from_account_id', sa.Uuid(), nullable=False),
    sa.Column('to_account_id', sa.Uuid(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('recorded_by', sa.Uuid(), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.Uuid(), nullable=True),
    sa.Column('cancel_reason', sa.String(length=500), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount > 0', name=op.f('ck_account_transfers_amount_positive')),
    sa.CheckConstraint('from_account_id <> to_account_id', name=op.f('ck_account_transfers_different_accounts')),
    sa.ForeignKeyConstraint(['cancelled_by'], ['users.id'], name=op.f('fk_account_transfers_cancelled_by_users')),
    sa.ForeignKeyConstraint(['from_account_id'], ['money_accounts.id'], name=op.f('fk_account_transfers_from_account_id_money_accounts')),
    sa.ForeignKeyConstraint(['recorded_by'], ['users.id'], name=op.f('fk_account_transfers_recorded_by_users')),
    sa.ForeignKeyConstraint(['to_account_id'], ['money_accounts.id'], name=op.f('fk_account_transfers_to_account_id_money_accounts')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_account_transfers'))
    )
    op.create_index(op.f('ix_account_transfers_from_account_id'), 'account_transfers', ['from_account_id'], unique=False)
    op.create_index(op.f('ix_account_transfers_to_account_id'), 'account_transfers', ['to_account_id'], unique=False)
    op.create_index(op.f('ix_account_transfers_transfer_date'), 'account_transfers', ['transfer_date'], unique=False)
    op.create_table('expenses',
    sa.Column('kind', sa.Enum('expense', 'payable', name='expense_kind', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('expense_date', sa.Date(), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=True),
    sa.Column('category_id', sa.Uuid(), nullable=False),
    sa.Column('payee', sa.String(length=120), nullable=True),
    sa.Column('description', sa.String(length=255), nullable=True),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('amount_paid', sa.Numeric(precision=14, scale=2), server_default='0', nullable=False),
    sa.Column('vehicle_id', sa.Uuid(), nullable=True),
    sa.Column('order_id', sa.Uuid(), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('receipt_key', sa.String(length=64), nullable=True),
    sa.Column('receipt_name', sa.String(length=255), nullable=True),
    sa.Column('receipt_type', sa.String(length=50), nullable=True),
    sa.Column('receipt_size', sa.Integer(), nullable=True),
    sa.Column('recorded_by', sa.Uuid(), nullable=False),
    sa.Column('edited_by', sa.Uuid(), nullable=True),
    sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.Uuid(), nullable=True),
    sa.Column('cancel_reason', sa.String(length=500), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind <> 'payable' OR due_date IS NOT NULL", name=op.f('ck_expenses_payable_has_due_date')),
    sa.CheckConstraint('amount > 0', name=op.f('ck_expenses_amount_positive')),
    sa.CheckConstraint('amount_paid >= 0 AND amount_paid <= amount', name=op.f('ck_expenses_paid_range')),
    sa.CheckConstraint('due_date IS NULL OR due_date >= expense_date', name=op.f('ck_expenses_due_after_date')),
    sa.ForeignKeyConstraint(['cancelled_by'], ['users.id'], name=op.f('fk_expenses_cancelled_by_users')),
    sa.ForeignKeyConstraint(['category_id'], ['expense_categories.id'], name=op.f('fk_expenses_category_id_expense_categories')),
    sa.ForeignKeyConstraint(['edited_by'], ['users.id'], name=op.f('fk_expenses_edited_by_users')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_expenses_order_id_orders')),
    sa.ForeignKeyConstraint(['recorded_by'], ['users.id'], name=op.f('fk_expenses_recorded_by_users')),
    sa.ForeignKeyConstraint(['vehicle_id'], ['vehicles.id'], name=op.f('fk_expenses_vehicle_id_vehicles')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_expenses'))
    )
    op.create_index(op.f('ix_expenses_category_id'), 'expenses', ['category_id'], unique=False)
    op.create_index(op.f('ix_expenses_due_date'), 'expenses', ['due_date'], unique=False)
    op.create_index(op.f('ix_expenses_expense_date'), 'expenses', ['expense_date'], unique=False)
    op.create_index(op.f('ix_expenses_kind'), 'expenses', ['kind'], unique=False)
    op.create_index(op.f('ix_expenses_order_id'), 'expenses', ['order_id'], unique=False)
    op.create_index(op.f('ix_expenses_vehicle_id'), 'expenses', ['vehicle_id'], unique=False)
    op.create_table('expense_payments',
    sa.Column('expense_id', sa.Uuid(), nullable=False),
    sa.Column('payment_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('recorded_by', sa.Uuid(), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.Uuid(), nullable=True),
    sa.Column('cancel_reason', sa.String(length=500), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount > 0', name=op.f('ck_expense_payments_amount_positive')),
    sa.ForeignKeyConstraint(['account_id'], ['money_accounts.id'], name=op.f('fk_expense_payments_account_id_money_accounts')),
    sa.ForeignKeyConstraint(['cancelled_by'], ['users.id'], name=op.f('fk_expense_payments_cancelled_by_users')),
    sa.ForeignKeyConstraint(['expense_id'], ['expenses.id'], name=op.f('fk_expense_payments_expense_id_expenses')),
    sa.ForeignKeyConstraint(['recorded_by'], ['users.id'], name=op.f('fk_expense_payments_recorded_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_expense_payments'))
    )
    op.create_index(op.f('ix_expense_payments_account_id'), 'expense_payments', ['account_id'], unique=False)
    op.create_index(op.f('ix_expense_payments_expense_id'), 'expense_payments', ['expense_id'], unique=False)
    op.create_index(op.f('ix_expense_payments_payment_date'), 'expense_payments', ['payment_date'], unique=False)
    op.add_column('sales', sa.Column('account_id', sa.Uuid(), nullable=True))
    op.create_index(op.f('ix_sales_account_id'), 'sales', ['account_id'], unique=False)
    op.create_foreign_key(op.f('fk_sales_account_id_money_accounts'), 'sales', 'money_accounts', ['account_id'], ['id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('fk_sales_account_id_money_accounts'), 'sales', type_='foreignkey')
    op.drop_index(op.f('ix_sales_account_id'), table_name='sales')
    op.drop_column('sales', 'account_id')
    op.drop_index(op.f('ix_expense_payments_payment_date'), table_name='expense_payments')
    op.drop_index(op.f('ix_expense_payments_expense_id'), table_name='expense_payments')
    op.drop_index(op.f('ix_expense_payments_account_id'), table_name='expense_payments')
    op.drop_table('expense_payments')
    op.drop_index(op.f('ix_expenses_vehicle_id'), table_name='expenses')
    op.drop_index(op.f('ix_expenses_order_id'), table_name='expenses')
    op.drop_index(op.f('ix_expenses_kind'), table_name='expenses')
    op.drop_index(op.f('ix_expenses_expense_date'), table_name='expenses')
    op.drop_index(op.f('ix_expenses_due_date'), table_name='expenses')
    op.drop_index(op.f('ix_expenses_category_id'), table_name='expenses')
    op.drop_table('expenses')
    op.drop_index(op.f('ix_account_transfers_transfer_date'), table_name='account_transfers')
    op.drop_index(op.f('ix_account_transfers_to_account_id'), table_name='account_transfers')
    op.drop_index(op.f('ix_account_transfers_from_account_id'), table_name='account_transfers')
    op.drop_table('account_transfers')
    op.drop_index(op.f('ix_account_adjustments_adjustment_date'), table_name='account_adjustments')
    op.drop_index(op.f('ix_account_adjustments_account_id'), table_name='account_adjustments')
    op.drop_table('account_adjustments')
    op.drop_index('uq_money_accounts_name_lower', table_name='money_accounts')
    op.drop_index('uq_money_accounts_code_lower', table_name='money_accounts')
    op.drop_table('money_accounts')
    op.drop_index('uq_expense_categories_name_lower', table_name='expense_categories')
    op.drop_table('expense_categories')
