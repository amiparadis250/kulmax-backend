"""incident rules: door open / cooling off types, incident settings

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-05 15:00:00

docs/specs/incidents.md, Phase 5b: time-based rules with admin settings, and two new incident
types (door open too long, cooling off).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ('out_of_range_minutes', '3'),
    ('no_data_minutes', '5'),
    ('first_data_minutes', '10'),
    ('door_open_minutes', '5'),
    ('cooling_off_minutes', '2'),
)


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(op.f('ck_incidents_incident_type'), 'incidents', type_='check')
    op.create_check_constraint(
        op.f('ck_incidents_incident_type'),
        'incidents',
        "type IN ('high', 'low', 'offline', 'door_open', 'cooling_off')",
    )
    op.create_table('incident_settings',
    *[sa.Column(name, sa.SmallInteger(), server_default=default, nullable=False) for name, default in COLUMNS],
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    *[sa.CheckConstraint(f'{name} BETWEEN 1 AND 120', name=op.f(f'ck_incident_settings_{name}_range')) for name, _ in COLUMNS],
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incident_settings'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('incident_settings')
    op.execute("DELETE FROM incidents WHERE type IN ('door_open', 'cooling_off')")
    op.drop_constraint(op.f('ck_incidents_incident_type'), 'incidents', type_='check')
    op.create_check_constraint(
        op.f('ck_incidents_incident_type'), 'incidents', "type IN ('high', 'low', 'offline')"
    )
