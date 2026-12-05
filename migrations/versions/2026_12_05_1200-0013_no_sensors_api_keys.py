"""no sensors: api keys, readings matched by plate and order

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-05 12:00:00

Owner decision 2026-12-05 (docs/specs/api_keys.md, readings.md Phase 5): Kulmax keeps no sensor
registry. The hardware provider's gateway posts with an API key; readings, positions and
incidents belong to the truck (and the order it carried), not to a sensor.

Existing data is kept: each reading gets its sensor's device id and the order its truck was
carrying at that time; a No data incident gets `recovered_at` from its offline period. Rows
without a truck cannot be kept (a reading must belong to a truck) and are deleted. Where two
sensors reported for one truck at the same instant, one row is kept.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # --- api_keys ------------------------------------------------------------------------------
    op.create_table('api_keys',
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('mode', sa.Enum('test', 'live', name='api_key_mode', native_enum=False, create_constraint=True, length=10), nullable=False),
    sa.Column('prefix', sa.String(length=16), nullable=False),
    sa.Column('key_hash', sa.String(length=64), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_api_keys_created_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_api_keys')),
    sa.UniqueConstraint('key_hash', name=op.f('uq_api_keys_key_hash'))
    )

    # --- ingest_unmatched ----------------------------------------------------------------------
    op.create_table('ingest_unmatched',
    sa.Column('plate', sa.String(length=20), nullable=False),
    sa.Column('device_id', sa.String(length=64), nullable=True),
    sa.Column('reading_count', sa.Integer(), nullable=False),
    sa.Column('first_measured_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_measured_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ingest_unmatched'))
    )
    op.create_index(op.f('ix_ingest_unmatched_received_at'), 'ingest_unmatched', ['received_at'], unique=False)

    # --- incidents: off sensors (before readings, they reference readings) ---------------------
    op.add_column('incidents', sa.Column('recovered_at', sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE incidents i SET recovered_at = p.ended_at "
        "FROM sensor_offline_periods p WHERE i.offline_period_id = p.id"
    )
    # One unresolved incident per truck and type: close older duplicates left by two sensors.
    op.execute(
        "UPDATE incidents SET status = 'resolved', resolved_at = now(), "
        "resolution_note = COALESCE(resolution_note, 'Closed by the move to one incident per truck "
        "(no sensors).') "
        "WHERE id IN (SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY vehicle_id, type "
        "ORDER BY opened_at DESC, id) AS n FROM incidents WHERE status <> 'resolved') d "
        "WHERE d.n > 1)"
    )
    op.drop_index('uq_incidents_unresolved_sensor_type', table_name='incidents', postgresql_where=sa.text("status <> 'resolved'"))
    op.drop_index(op.f('ix_incidents_sensor_id'), table_name='incidents')
    op.drop_constraint(op.f('fk_incidents_sensor_id_sensors'), 'incidents', type_='foreignkey')
    op.drop_constraint(op.f('fk_incidents_offline_period_id_sensor_offline_periods'), 'incidents', type_='foreignkey')
    op.drop_column('incidents', 'sensor_id')
    op.drop_column('incidents', 'offline_period_id')
    op.create_index('uq_incidents_unresolved_vehicle_type', 'incidents', ['vehicle_id', 'type'], unique=True, postgresql_where=sa.text("status <> 'resolved'"))

    # --- readings: truck + order, no sensor ----------------------------------------------------
    op.add_column('readings', sa.Column('order_id', sa.Uuid(), nullable=True))
    op.add_column('readings', sa.Column('device_id', sa.String(length=64), nullable=True))
    op.execute("UPDATE readings r SET device_id = s.device_id FROM sensors s WHERE r.sensor_id = s.id")
    # Incidents point at readings: detach the ones about to go (no truck, or duplicates).
    op.execute(
        "CREATE TEMP TABLE readings_dropped AS SELECT id FROM readings WHERE vehicle_id IS NULL "
        "UNION SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY vehicle_id, measured_at "
        "ORDER BY received_at, id) AS n FROM readings WHERE vehicle_id IS NOT NULL) d WHERE d.n > 1"
    )
    op.execute("UPDATE incidents SET first_reading_id = NULL WHERE first_reading_id IN (SELECT id FROM readings_dropped)")
    op.execute("UPDATE incidents SET latest_reading_id = NULL WHERE latest_reading_id IN (SELECT id FROM readings_dropped)")
    op.execute("DELETE FROM readings WHERE id IN (SELECT id FROM readings_dropped)")
    op.execute("DROP TABLE readings_dropped")
    # The order each truck was carrying at the reading's time (latest dispatch wins).
    op.execute(
        "UPDATE readings r SET order_id = ("
        "SELECT o.id FROM orders o WHERE o.vehicle_id = r.vehicle_id "
        "AND o.dispatched_at IS NOT NULL AND o.dispatched_at <= r.measured_at "
        "AND (o.delivered_at IS NULL OR r.measured_at < o.delivered_at) "
        "ORDER BY o.dispatched_at DESC LIMIT 1)"
    )
    op.drop_constraint('uq_readings_sensor_measured_at', 'readings', type_='unique')
    op.drop_constraint(op.f('fk_readings_sensor_id_sensors'), 'readings', type_='foreignkey')
    op.drop_column('readings', 'sensor_id')
    op.alter_column('readings', 'vehicle_id', existing_type=sa.Uuid(), nullable=False)
    op.create_unique_constraint('uq_readings_vehicle_measured_at', 'readings', ['vehicle_id', 'measured_at'])
    op.create_foreign_key(op.f('fk_readings_order_id_orders'), 'readings', 'orders', ['order_id'], ['id'])
    op.create_index(op.f('ix_readings_order_id'), 'readings', ['order_id'], unique=False)

    # --- positions: truck, no sensor -----------------------------------------------------------
    op.execute("DELETE FROM positions WHERE vehicle_id IS NULL")
    op.execute(
        "DELETE FROM positions WHERE id IN (SELECT id FROM (SELECT id, row_number() OVER "
        "(PARTITION BY vehicle_id, measured_at ORDER BY id) AS n FROM positions) d WHERE d.n > 1)"
    )
    op.drop_constraint('uq_positions_sensor_measured_at', 'positions', type_='unique')
    op.drop_constraint(op.f('fk_positions_sensor_id_sensors'), 'positions', type_='foreignkey')
    op.drop_column('positions', 'sensor_id')
    op.alter_column('positions', 'vehicle_id', existing_type=sa.Uuid(), nullable=False)
    op.create_unique_constraint('uq_positions_vehicle_measured_at', 'positions', ['vehicle_id', 'measured_at'])

    # --- sensors: gone -------------------------------------------------------------------------
    op.drop_index('uq_sensor_offline_periods_open', table_name='sensor_offline_periods', postgresql_where=sa.text('ended_at IS NULL'))
    op.drop_index(op.f('ix_sensor_offline_periods_sensor_id'), table_name='sensor_offline_periods')
    op.drop_table('sensor_offline_periods')
    op.drop_index(op.f('ix_sensors_vehicle_id'), table_name='sensors')
    op.drop_table('sensors')


def downgrade() -> None:
    """Not supported: the sensor registry and its device tokens cannot be rebuilt from the data
    left after the upgrade. Restore the database backup taken before upgrading instead."""
    raise NotImplementedError("0013 cannot be downgraded; restore a backup from before 0013")
