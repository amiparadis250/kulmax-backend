"""Business rules for `readings`; the public interface of the feature. See docs/specs/readings.md.

Ingest (Phase 5, no sensors): check the API key → parse the gateway payload → match the plate to
a truck → match each reading to the order the truck was carrying at that time → store readings
and positions (gateway retries are ignored) → commit → publish `reading.recorded` per new
reading, oldest first (`incidents` evaluates them). A test key does everything but store.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.errors import BusinessRuleError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.api_keys import service as api_keys_service
from app.features.orders import service as orders_service
from app.features.orders.models import Order
from app.features.readings import repository
from app.features.readings.adapters import KulmaxV1Payload, ReadingIn, parse_kulmax_v1
from app.features.readings.events import READING_RECORDED, ReadingRecorded
from app.features.readings.models import IngestUnmatched, Reading
from app.features.readings.schemas import (
    IngestResult,
    LatestReadingRead,
    ReadingRead,
    RejectedReading,
    UnmatchedBatchRead,
)
from app.features.tracking import service as tracking_service
from app.features.vehicles import service as vehicles_service
from app.features.vehicles.models import VehicleType

logger = logging.getLogger(__name__)
FUTURE_TOLERANCE = timedelta(minutes=5)


class _OrderMatcher:
    """Finds the order a truck was carrying at each reading's time; consecutive readings
    usually share a trip, so the last match is tried first."""

    def __init__(self, session: AsyncSession, vehicle_id: uuid.UUID) -> None:
        self.session, self.vehicle_id = session, vehicle_id
        self.last: Order | None = None

    @staticmethod
    def _covers(order: Order, at: datetime) -> bool:
        return (
            order.dispatched_at is not None
            and order.dispatched_at <= at
            and (order.delivered_at is None or at < order.delivered_at)
        )

    async def at(self, at: datetime) -> Order | None:
        if self.last is not None and self._covers(self.last, at):
            return self.last
        order = await orders_service.order_on_trip_at(self.session, self.vehicle_id, at)
        if order is not None:
            self.last = order
        return order


async def ingest(
    session: AsyncSession, payload: KulmaxV1Payload, api_key: str | None
) -> IngestResult:
    key = await api_keys_service.authenticate(session, api_key)
    parsed = parse_kulmax_v1(payload)

    now = utcnow()
    rejected = [RejectedReading(index=i, reason=r) for i, r in parsed.rejected]
    valid: list[ReadingIn] = []
    for index, item in parsed.readings:
        if item.measured_at > now + FUTURE_TOLERANCE:
            rejected.append(RejectedReading(index=index, reason="measured_at: in the future"))
        else:
            valid.append(item)
    valid.sort(key=lambda r: r.measured_at)
    rejected.sort(key=lambda r: r.index)

    truck = await vehicles_service.active_vehicle_by_plate(session, parsed.vehicle_plate)
    if truck is None:
        logger.warning(
            "Readings for unknown plate %r from device %s (%s key)",
            parsed.vehicle_plate,
            parsed.device_id,
            key.name,
        )
        if not key.is_test:
            repository.add_unmatched(
                session,
                IngestUnmatched(
                    plate=parsed.vehicle_plate[:20],
                    device_id=parsed.device_id,
                    reading_count=len(valid),
                    first_measured_at=valid[0].measured_at if valid else None,
                    last_measured_at=valid[-1].measured_at if valid else None,
                    received_at=now,
                ),
            )
        await session.commit()
        return IngestResult(
            accepted=0,
            duplicates=0,
            rejected=rejected,
            positions=0,
            unmatched_plate=True,
            stored=not key.is_test,
            vehicle_id=None,
            orders=[],
        )

    matcher = _OrderMatcher(session, truck.id)
    matched: list[tuple[ReadingIn, Order | None]] = [
        (r, await matcher.at(r.measured_at)) for r in valid
    ]
    order_ids: list[uuid.UUID] = []
    for _, order in matched:
        if order is not None and order.id not in order_ids:
            order_ids.append(order.id)
    points = [r.position for r in valid if r.position is not None]

    if key.is_test:
        seen = await repository.existing_times(session, truck.id, [r.measured_at for r in valid])
        await session.commit()  # only the key's last_used_at
        return IngestResult(
            accepted=len(valid) - len(seen),
            duplicates=len(seen),
            rejected=rejected,
            positions=len(points),
            unmatched_plate=False,
            stored=False,
            vehicle_id=truck.id,
            orders=order_ids,
        )

    new: list[tuple[uuid.UUID, ReadingIn, Order | None]] = []
    for item, order in matched:
        reading_id = await repository.insert_new(
            session,
            {
                "vehicle_id": truck.id,
                "order_id": order.id if order else None,
                "device_id": parsed.device_id,
                "temperature_c": Decimal(str(item.temperature_c)),
                "measured_at": item.measured_at,
                "received_at": now,
                "humidity_pct": item.humidity_pct,
                "door_open": item.door_open,
                "cooling_on": item.cooling_on,
                "battery_pct": item.battery_pct,
                "power_source": item.power_source,
                "signal_dbm": item.signal_dbm,
            },
        )
        if reading_id is not None:
            new.append((reading_id, item, order))

    positions = await tracking_service.record_positions(session, truck.id, points)
    await session.commit()

    for reading_id, item, order in new:
        await events.publish(
            READING_RECORDED,
            ReadingRecorded(
                reading_id=reading_id,
                vehicle_id=truck.id,
                order_id=order.id if order else None,
                temperature_c=item.temperature_c,
                measured_at=item.measured_at,
                door_open=item.door_open,
                cooling_on=item.cooling_on,
            ),
        )
    return IngestResult(
        accepted=len(new),
        duplicates=len(valid) - len(new),
        rejected=rejected,
        positions=positions,
        unmatched_plate=False,
        stored=True,
        vehicle_id=truck.id,
        orders=order_ids,
    )


async def list_unmatched(session: AsyncSession, limit: int = 100) -> list[UnmatchedBatchRead]:
    rows = await repository.list_unmatched(session, limit)
    return [UnmatchedBatchRead.model_validate(r) for r in rows]


# --- reading -----------------------------------------------------------------------------------


def to_read(r: Reading) -> ReadingRead:
    return ReadingRead(
        id=r.id,
        vehicle_id=r.vehicle_id,
        order_id=r.order_id,
        device_id=r.device_id,
        temperature_c=float(r.temperature_c),
        measured_at=r.measured_at,
        received_at=r.received_at,
        humidity_pct=r.humidity_pct,
        door_open=r.door_open,
        cooling_on=r.cooling_on,
        battery_pct=r.battery_pct,
        power_source=r.power_source,
        signal_dbm=r.signal_dbm,
    )


async def list_readings(
    session: AsyncSession,
    params: PageParams,
    *,
    vehicle_id: uuid.UUID | None,
    order_id: uuid.UUID | None,
    start: datetime | None,
    end: datetime | None,
) -> tuple[Sequence[Reading], int]:
    if vehicle_id is None and order_id is None:
        raise BusinessRuleError(
            "Choose a truck or an order",
            code="validation_error",
            details={"fields": {"vehicle_id": "vehicle_id or order_id is required"}},
        )
    return await repository.list_readings(
        session,
        vehicle_id=vehicle_id,
        order_id=order_id,
        start=start,
        end=end,
        offset=params.offset,
        limit=params.limit,
    )


async def previous_reading(
    session: AsyncSession, vehicle_id: uuid.UUID, before: datetime
) -> Reading | None:
    """The truck's reading just before `before` (the incidents blip filter)."""
    return await repository.previous(session, vehicle_id, before)


async def last_measured_at(
    session: AsyncSession, vehicle_id: uuid.UUID, since: datetime
) -> datetime | None:
    """The truck's newest reading time at or after `since` (the incidents no-data check)."""
    return await repository.newest_since(session, vehicle_id, since)


async def trip_readings(
    session: AsyncSession, order_id: uuid.UUID, start: datetime, end: datetime
) -> list[ReadingRead]:
    """The order's readings in [start, end], oldest first (incidents' time-based rules)."""
    rows, _ = await repository.list_readings(
        session, vehicle_id=None, order_id=order_id, start=start, end=end, offset=0, limit=2000
    )
    return [to_read(r) for r in rows]


async def readings_between(
    session: AsyncSession, vehicle_id: uuid.UUID, start: datetime, end: datetime
) -> list[ReadingRead]:
    rows, _ = await repository.list_readings(
        session, vehicle_id=vehicle_id, order_id=None, start=start, end=end, offset=0, limit=2000
    )
    return [to_read(r) for r in rows]


async def latest(session: AsyncSession) -> list[LatestReadingRead]:
    """Each active cold-chain truck with its newest reading and position (the fleet view)."""
    trucks, _ = await vehicles_service.list_vehicles(
        session, PageParams(page=1, limit=100), vehicle_type=VehicleType.COLD_CHAIN, is_active=True
    )
    ids = [t.id for t in trucks]
    readings = await repository.latest_for_vehicles(session, ids)
    out: list[LatestReadingRead] = []
    for truck in trucks:
        reading = readings.get(truck.id)
        position = await tracking_service.latest_position(session, truck.id)
        out.append(
            LatestReadingRead(
                vehicle_id=truck.id,
                plate=truck.plate,
                in_service=truck.in_service,
                temperature_c=float(reading.temperature_c) if reading else None,
                measured_at=reading.measured_at if reading else None,
                humidity_pct=reading.humidity_pct if reading else None,
                door_open=reading.door_open if reading else None,
                cooling_on=reading.cooling_on if reading else None,
                battery_pct=reading.battery_pct if reading else None,
                power_source=reading.power_source if reading else None,
                signal_dbm=reading.signal_dbm if reading else None,
                lat=position.lat if position else None,
                lng=position.lng if position else None,
                speed_kmh=position.speed_kmh if position else None,
                heading_deg=position.heading_deg if position else None,
                position_at=position.measured_at if position else None,
            )
        )
    return out


async def temperature_buckets(
    session: AsyncSession,
    vehicle_id: uuid.UUID,
    *,
    start: datetime,
    end: datetime,
    size: timedelta | None,
    origin: datetime,
    limit: int = 20_000,
) -> list[tuple[datetime, float, float, float, int]]:
    """Min / avg / max / count of the truck's readings per bucket (reports.md); avg to 0.1 °C."""
    rows = await repository.temperature_buckets(
        session,
        vehicle_id=vehicle_id,
        start=start,
        end=end,
        size=size,
        origin=origin,
        limit=limit,
    )
    return [
        (at, float(low), round(float(mean), 1), float(high), int(count))
        for at, low, mean, high, count in rows
    ]
