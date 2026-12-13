"""Business rules for `incidents`; the public interface of the feature. See docs/specs/incidents.md.

Phase 5 (no sensors): incidents belong to a truck and the order it carries. Phase 5b: each rule
needs its condition to hold continuously, reading after reading on the same trip, for a set time
(admin settings): too warm / too cold against the order's limits, door open, cooling off. No data
comes from a worker job. One unresolved incident per truck and type; back to normal marks it
recovered, and a person still resolves it.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.auth import CurrentUser
from app.core.errors import BusinessRuleError, NotFoundError
from app.core.pagination import PageParams
from app.core.time import utcnow
from app.features.incidents import repository
from app.features.incidents.events import (
    INCIDENT_ACKNOWLEDGED,
    INCIDENT_RECOVERED,
    INCIDENT_RESOLVED,
    INCIDENTS_OPENED,
    IncidentChanged,
    IncidentRecovered,
    IncidentsOpened,
    OpenedItem,
)
from app.features.incidents.models import (
    Incident,
    IncidentSettings,
    IncidentStatus,
    IncidentType,
)
from app.features.incidents.repository import IncidentFilters
from app.features.incidents.schemas import (
    IncidentDetail,
    IncidentRead,
    IncidentSettingsRead,
    IncidentSettingsUpdate,
)
from app.features.orders import service as orders_service
from app.features.orders.events import OrderStatusChanged
from app.features.orders.models import Order, ServiceType
from app.features.readings import service as readings_service
from app.features.readings.events import ReadingRecorded
from app.features.readings.schemas import ReadingRead
from app.features.tracking import service as tracking_service
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service

DELIVERED_NOTE = "Closed automatically: the order was delivered."


# --- settings ------------------------------------------------------------------------------------


async def get_settings(session: AsyncSession) -> IncidentSettingsRead:
    row = await repository.settings(session)
    await session.commit()
    return IncidentSettingsRead.model_validate(row)


async def update_settings(
    session: AsyncSession, data: IncidentSettingsUpdate
) -> IncidentSettingsRead:
    row = await repository.settings(session)
    changes = data.model_dump(exclude_unset=True)
    nulls = [name for name, value in changes.items() if value is None]
    if nulls:
        raise BusinessRuleError(
            "Request validation failed",
            code="validation_error",
            details={"fields": dict.fromkeys(nulls, "Cannot be empty")},
        )
    for name, value in changes.items():
        setattr(row, name, value)
    await session.commit()
    return IncidentSettingsRead.model_validate(row)


# --- rules ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Sample:
    temperature_c: float
    door_open: bool | None
    cooling_on: bool | None


@dataclass(frozen=True)
class _Rule:
    """`bad` answers True (problem), False (normal) or None (the reading doesn't say)."""

    type: IncidentType
    minutes: int
    bad: Callable[[_Sample], bool | None]


def _rules(order: Order, settings: IncidentSettings) -> list[_Rule]:
    rules: list[_Rule] = []
    if order.min_temp_c is not None and order.max_temp_c is not None:
        low, high = float(order.min_temp_c), float(order.max_temp_c)
        # Equal to a limit is fine.
        rules.append(
            _Rule(
                IncidentType.HIGH, settings.out_of_range_minutes, lambda r: r.temperature_c > high
            )
        )
        rules.append(
            _Rule(IncidentType.LOW, settings.out_of_range_minutes, lambda r: r.temperature_c < low)
        )
    rules.append(
        _Rule(
            IncidentType.DOOR_OPEN,
            settings.door_open_minutes,
            lambda r: None if r.door_open is None else r.door_open,
        )
    )
    rules.append(
        _Rule(
            IncidentType.COOLING_OFF,
            settings.cooling_off_minutes,
            lambda r: None if r.cooling_on is None else not r.cooling_on,
        )
    )
    return rules


def _sample(r: ReadingRead | ReadingRecorded) -> _Sample:
    return _Sample(temperature_c=r.temperature_c, door_open=r.door_open, cooling_on=r.cooling_on)


def _streak(rule: _Rule, trip: Sequence[ReadingRead]) -> list[ReadingRead]:
    """The run of bad readings that ends with the newest one (newest last)."""
    run: list[ReadingRead] = []
    for r in reversed(trip):
        if rule.bad(_sample(r)) is not True:
            break
        run.append(r)
    return list(reversed(run))


def _worst(kind: IncidentType, temps: Sequence[float]) -> Decimal | None:
    if kind == IncidentType.HIGH:
        return Decimal(str(max(temps)))
    if kind == IncidentType.LOW:
        return Decimal(str(min(temps)))
    return None


async def _position(
    session: AsyncSession, vehicle_id: uuid.UUID
) -> tuple[Decimal | None, Decimal | None]:
    pos = await tracking_service.latest_position(session, vehicle_id)
    return (Decimal(str(pos.lat)), Decimal(str(pos.lng))) if pos else (None, None)


def _opened_item(incident: Incident) -> OpenedItem:
    return OpenedItem(
        incident_id=incident.id,
        type=incident.type.value,
        vehicle_id=incident.vehicle_id,
        order_id=incident.order_id,
    )


def _recovered_event(incident: Incident) -> IncidentRecovered:
    return IncidentRecovered(
        incident_id=incident.id,
        type=incident.type.value,
        vehicle_id=incident.vehicle_id,
        order_id=incident.order_id,
    )


async def _cold_chain_order(session: AsyncSession, order_id: uuid.UUID | None) -> Order | None:
    if order_id is None:
        return None
    try:
        order = await orders_service.get_order(session, order_id)
    except NotFoundError:
        return None
    return order if order.service_type == ServiceType.COLD_CHAIN else None


async def evaluate_reading(session: AsyncSession, event: ReadingRecorded) -> list[Incident]:
    """Called for every new reading, oldest first. Returns the incidents opened."""
    unresolved = {
        i.type: i for i in await repository.unresolved_for_vehicle(session, event.vehicle_id)
    }
    recovered: list[Incident] = []

    # Data again: the truck's No data incident has recovered.
    gap = unresolved.get(IncidentType.OFFLINE)
    if gap is not None and gap.recovered_at is None and event.measured_at >= gap.opened_at:
        gap.recovered_at = event.measured_at
        recovered.append(gap)

    opened: list[Incident] = []
    order = await _cold_chain_order(session, event.order_id)
    if order is not None and await vehicles_service.is_monitored(session, event.vehicle_id):
        settings = await repository.settings(session)
        rules = _rules(order, settings)
        longest = max(rule.minutes for rule in rules)
        trip = await readings_service.trip_readings(
            session,
            order.id,
            event.measured_at - timedelta(minutes=longest + 15),
            event.measured_at,
        )
        now = _sample(event)
        for rule in rules:
            state = rule.bad(now)
            existing = unresolved.get(rule.type)
            if state is False:
                if existing is not None and existing.recovered_at is None:
                    existing.recovered_at = event.measured_at
                    recovered.append(existing)
                continue
            if state is None:
                continue
            if existing is not None:
                # Still bad: the open incident takes the reading (and a worse peak).
                existing.latest_reading_id = event.reading_id
                existing.recovered_at = None
                peak = _worst(
                    rule.type,
                    [event.temperature_c]
                    + (
                        []
                        if existing.peak_temperature_c is None
                        else [float(existing.peak_temperature_c)]
                    ),
                )
                if peak is not None:
                    existing.peak_temperature_c = peak
                continue
            run = _streak(rule, trip)
            if not run or event.measured_at - run[0].measured_at < timedelta(minutes=rule.minutes):
                continue
            lat, lng = await _position(session, event.vehicle_id)
            incident = Incident(
                vehicle_id=event.vehicle_id,
                order_id=order.id,
                type=rule.type,
                status=IncidentStatus.OPEN,
                opened_at=event.measured_at,
                first_reading_id=run[0].id,
                latest_reading_id=event.reading_id,
                peak_temperature_c=_worst(rule.type, [r.temperature_c for r in run]),
                limit_min_c=order.min_temp_c,
                limit_max_c=order.max_temp_c,
                lat=lat,
                lng=lng,
            )
            session.add(incident)
            opened.append(incident)

    await session.commit()
    for incident in opened:
        await events.publish(INCIDENTS_OPENED, IncidentsOpened(items=[_opened_item(incident)]))
    for incident in recovered:
        await events.publish(INCIDENT_RECOVERED, _recovered_event(incident))
    return opened


async def check_no_data(session: AsyncSession, now: datetime | None = None) -> list[Incident]:
    """The worker's no-data check: every cold-chain order on the road whose truck has gone
    quiet gets a `offline` (No data) incident, unless one is already unresolved."""
    now = now or utcnow()
    settings = await repository.settings(session)
    no_data = timedelta(minutes=settings.no_data_minutes)
    first_data = timedelta(minutes=settings.first_data_minutes)
    opened: list[Incident] = []
    for order in await orders_service.dispatched_cold_chain_orders(session):
        if order.vehicle_id is None or order.dispatched_at is None:
            continue
        if not await vehicles_service.is_monitored(session, order.vehicle_id):
            continue
        newest = await readings_service.last_measured_at(
            session, order.vehicle_id, order.dispatched_at
        )
        quiet = now - order.dispatched_at > first_data if newest is None else now - newest > no_data
        if not quiet:
            continue
        existing = await repository.unresolved(session, order.vehicle_id, IncidentType.OFFLINE)
        if existing is not None:
            if existing.recovered_at is not None:
                existing.recovered_at = None  # quiet again before anyone resolved it
            continue
        lat, lng = await _position(session, order.vehicle_id)
        incident = Incident(
            vehicle_id=order.vehicle_id,
            order_id=order.id,
            type=IncidentType.OFFLINE,
            status=IncidentStatus.OPEN,
            opened_at=now,
            limit_min_c=order.min_temp_c,
            limit_max_c=order.max_temp_c,
            lat=lat,
            lng=lng,
        )
        session.add(incident)
        opened.append(incident)
    await session.commit()
    if opened:
        await events.publish(
            INCIDENTS_OPENED,
            IncidentsOpened(items=[_opened_item(i) for i in opened], grouped=True),
        )
    return opened


async def close_no_data_on_delivery(session: AsyncSession, event: OrderStatusChanged) -> int:
    """The trip is over: its No data incident has nothing left to watch. Other types stay for a
    person to review. Returns how many were closed."""
    if event.new_status != "delivered":
        return 0
    gaps = await repository.unresolved_for_order(session, event.order_id, IncidentType.OFFLINE)
    now = utcnow()
    for gap in gaps:
        gap.status = IncidentStatus.RESOLVED
        gap.resolved_at = now
        gap.resolution_note = DELIVERED_NOTE
    await session.commit()
    for gap in gaps:
        await events.publish(INCIDENT_RESOLVED, IncidentChanged(incident_id=gap.id, by=None))
    return len(gaps)


# --- views ---------------------------------------------------------------------------------------


def _f(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


async def to_read(session: AsyncSession, incidents: Sequence[Incident]) -> list[IncidentRead]:
    plates = await vehicles_service.plates_by_ids(session, {i.vehicle_id for i in incidents})
    refs = await orders_service.references_by_ids(
        session, {i.order_id for i in incidents if i.order_id}
    )
    names = await users_service.names_by_ids(
        session,
        {i.acknowledged_by for i in incidents if i.acknowledged_by}
        | {i.resolved_by for i in incidents if i.resolved_by},
    )
    return [
        IncidentRead(
            id=i.id,
            vehicle_id=i.vehicle_id,
            vehicle_plate=plates.get(i.vehicle_id, ""),
            order_id=i.order_id,
            order_reference=refs.get(i.order_id) if i.order_id else None,
            type=i.type,
            status=i.status,
            opened_at=i.opened_at,
            acknowledged_by=i.acknowledged_by,
            acknowledged_by_name=names.get(i.acknowledged_by) if i.acknowledged_by else None,
            acknowledged_at=i.acknowledged_at,
            resolved_by=i.resolved_by,
            resolved_by_name=names.get(i.resolved_by) if i.resolved_by else None,
            resolved_at=i.resolved_at,
            resolution_note=i.resolution_note,
            peak_temperature_c=_f(i.peak_temperature_c),
            limit_min_c=_f(i.limit_min_c),
            limit_max_c=_f(i.limit_max_c),
            recovered_at=i.recovered_at,
            lat=_f(i.lat),
            lng=_f(i.lng),
        )
        for i in incidents
    ]


async def get_incident(session: AsyncSession, incident_id: uuid.UUID) -> Incident:
    incident = await repository.get(session, incident_id)
    if incident is None:
        raise NotFoundError("Incident not found")
    return incident


async def detail(session: AsyncSession, incident_id: uuid.UUID) -> IncidentDetail:
    """The incident with readings and positions from 2 h before to 1 h after (or now)."""
    incident = await get_incident(session, incident_id)
    start = incident.opened_at - timedelta(hours=2)
    end = (incident.resolved_at or utcnow()) + timedelta(hours=1)
    end = min(end, start + timedelta(days=7))
    base = (await to_read(session, [incident]))[0]
    return IncidentDetail(
        **base.model_dump(),
        readings=await readings_service.readings_between(session, incident.vehicle_id, start, end),
        positions=await tracking_service.route(session, incident.vehicle_id, start, end),
        reminders=[],  # WhatsApp / email reminders: Phase 6
    )


async def list_incidents(
    session: AsyncSession, params: PageParams, filters: IncidentFilters
) -> tuple[Sequence[Incident], int]:
    return await repository.list_incidents(
        session, filters, offset=params.offset, limit=params.limit
    )


async def active(session: AsyncSession) -> Sequence[Incident]:
    rows, _ = await repository.list_incidents(
        session,
        IncidentFilters(statuses=(IncidentStatus.OPEN, IncidentStatus.ACKNOWLEDGED)),
        offset=0,
        limit=500,
    )
    return rows


def _transition(incident: Incident, to: IncidentStatus, allowed: list[str]) -> BusinessRuleError:
    return BusinessRuleError(
        "Acknowledge the incident before resolving it"
        if to == IncidentStatus.RESOLVED
        else f"This incident is already {incident.status.value}",
        code="invalid_status_transition",
        details={"from": incident.status.value, "to": to.value, "allowed": allowed},
    )


async def acknowledge(session: AsyncSession, user: CurrentUser, incident_id: uuid.UUID) -> Incident:
    incident = await repository.get(session, incident_id, lock=True)
    if incident is None:
        raise NotFoundError("Incident not found")
    if incident.status != IncidentStatus.OPEN:
        allowed = ["resolved"] if incident.status == IncidentStatus.ACKNOWLEDGED else []
        raise _transition(incident, IncidentStatus.ACKNOWLEDGED, allowed)
    incident.status = IncidentStatus.ACKNOWLEDGED
    incident.acknowledged_by = user.id
    incident.acknowledged_at = utcnow()
    await session.commit()
    await events.publish(
        INCIDENT_ACKNOWLEDGED, IncidentChanged(incident_id=incident.id, by=user.id)
    )
    return await get_incident(session, incident.id)


async def resolve(
    session: AsyncSession, user: CurrentUser, incident_id: uuid.UUID, note: str
) -> Incident:
    incident = await repository.get(session, incident_id, lock=True)
    if incident is None:
        raise NotFoundError("Incident not found")
    if incident.status != IncidentStatus.ACKNOWLEDGED:
        allowed = ["acknowledged"] if incident.status == IncidentStatus.OPEN else []
        raise _transition(incident, IncidentStatus.RESOLVED, allowed)
    incident.status = IncidentStatus.RESOLVED
    incident.resolved_by = user.id
    incident.resolved_at = utcnow()
    incident.resolution_note = note
    await session.commit()
    await events.publish(INCIDENT_RESOLVED, IncidentChanged(incident_id=incident.id, by=user.id))
    return await get_incident(session, incident.id)


async def backdate_handling_for_import(
    session: AsyncSession, incident_id: uuid.UUID, acknowledged_at: datetime, resolved_at: datetime
) -> None:
    """Example history only (app/seed_incidents.py): handled during the trip, not today."""
    incident = await get_incident(session, incident_id)
    incident.acknowledged_at = acknowledged_at
    incident.resolved_at = resolved_at
    await session.commit()


async def for_order(session: AsyncSession, order_id: uuid.UUID) -> Sequence[Incident]:
    rows, _ = await repository.list_incidents(
        session, IncidentFilters(order_id=order_id), offset=0, limit=50
    )
    return rows


async def incidents_between(
    session: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    incident_type: IncidentType | None = None,
    statuses: Sequence[IncidentStatus] = (),
    vehicle_id: uuid.UUID | None = None,
    limit: int = 10_000,
) -> list[IncidentRead]:
    """Incidents opened in [start, end), newest first (reports.md)."""
    rows, _ = await repository.list_incidents(
        session,
        IncidentFilters(
            statuses=statuses, type=incident_type, vehicle_id=vehicle_id, start=start, end=end
        ),
        offset=0,
        limit=limit,
    )
    return await to_read(session, rows)
