"""whatsapp alerts: notification settings, notifications linked to incidents

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-05 17:00:00

docs/specs/notifications.md, Phase 6a.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('notification_settings',
    sa.Column('reminder_interval_minutes', sa.SmallInteger(), server_default='15', nullable=False),
    sa.Column('max_whatsapp_reminders', sa.SmallInteger(), server_default='3', nullable=False),
    sa.Column('whatsapp_enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('email_enabled', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('whatsapp_status', sa.String(length=30), nullable=True),
    sa.Column('whatsapp_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('reminder_interval_minutes BETWEEN 5 AND 240', name=op.f('ck_notification_settings_reminder_interval_range')),
    sa.CheckConstraint('max_whatsapp_reminders BETWEEN 0 AND 10', name=op.f('ck_notification_settings_max_reminders_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_notification_settings'))
    )
    # Notifications that point at an incident that no longer exists cannot get the key.
    op.execute(
        "UPDATE notifications SET incident_id = NULL WHERE incident_id IS NOT NULL "
        "AND incident_id NOT IN (SELECT id FROM incidents)"
    )
    op.create_foreign_key(op.f('fk_notifications_incident_id_incidents'), 'notifications', 'incidents', ['incident_id'], ['id'])
    op.create_index(op.f('ix_notifications_incident_id'), 'notifications', ['incident_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_notifications_incident_id'), table_name='notifications')
    op.drop_constraint(op.f('fk_notifications_incident_id_incidents'), 'notifications', type_='foreignkey')
    op.drop_table('notification_settings')
