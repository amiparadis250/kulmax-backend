"""Business rules for `incidents`; the public interface of the feature. See docs/specs/incidents.md.

High / low: a reading outside the limits of the order the truck is carrying (owner decision
2026-11-30: limits live on the order), confirmed by the previous reading being out the same way
(blip filter). Offline: from the sensors' offline check. One unresolved incident per sensor and
type; it stays open until a person resolves it.
"""

import uuid
from collections.abc import Sequence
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
    INCIDENT_RESOLVED,
    INCIDENTS_OPENED,
    IncidentChanged,
    IncidentsOpened,
    OpenedItem,
)
from app.features.incidents.models import Incident, IncidentStatus, IncidentType
from app.features.incidents.repository import IncidentFilters
from app.features.incidents.schemas import IncidentDetail, IncidentRead
from app.features.orders import service as orders_service
from app.features.orders.models import ServiceType
from app.features.readings import service as readings_service
from app.features.readings.events import ReadingRecorded
from app.features.sensors.events import SensorsOfflineDetected
from app.features.tracking import service as tracking_service
from app.features.users import service as users_service
from app.features.vehicles import service as vehicles_service


def _direction(temp: float, low: float, high: float) -> IncidentType | None:
    if temp > high:
        return IncidentType.HIGH
    if temp < low:
        return IncidentType.LOW
    return None  # equal to a limit is fine


async def _position(
    session: AsyncSession, vehicle_id: uuid.UUID
) -> tuple[Decimal | None, Decimal | None]:
    pos = await tracking_service.latest_position(session, vehicle_id)
    return (Decimal(str(pos.lat)), Decimal(str(pos.lng))) if pos else (None, None)


async def evaluate_reading(session: AsyncSession, event: ReadingRecorded) -> Incident | None:
    """Called for every new reading. Returns the incident opened, if any."""
    if event.vehicle_id is None or not await vehicles_service.is_monitored(
        session, event.vehicle_id
    ):
        return None
    order = await orders_service.carried_order(session, event.vehicle_id)
    if (
        order is None
        or order.service_type != ServiceType.COLD_CHAIN
        or order.min_temp_c is None
        or order.max_temp_c is None
    ):
        return None  # an empty truck (or other goods) has no limits to break
    low, high = float(order.min_temp_c), float(order.max_temp_c)
    kind = _direction(event.temperature_c, low, high)
    if kind is None:
        return None

    existing = await repository.unresolved(session, event.sensor_id, kind)
    if existing is not None:
        # Still bad: keep the worst value and the latest reading on the open incident.
        peak = float(existing.peak_temperature_c or event.temperature_c)
        worse = (
            event.temperature_c > peak if kind == IncidentType.HIGH else event.temperature_c < peak
        )
        if worse:
            existing.peak_temperature_c = Decimal(str(event.temperature_c))
        existing.latest_reading_id = event.reading_id
        await session.commit()
        return None

    previous = await readings_service.previous_reading(session, event.sensor_id, event.measured_at)
    if previous is None or _direction(float(previous.temperature_c), low, high) != kind:
        return None  # blip filter: two in a row before an incident opens

    lat, lng = await _position(session, event.vehicle_id)
    pair = (float(previous.temperature_c), event.temperature_c)
    incident = Incident(
        sensor_id=event.sensor_id,
        vehicle_id=event.vehicle_id,
        order_id=order.id,
        type=kind,
        status=IncidentStatus.OPEN,
        opened_at=event.measured_at,
        first_reading_id=previous.id,
        latest_reading_id=event.reading_id,
        peak_temperature_c=Decimal(str(max(pair) if kind == IncidentType.HIGH else min(pair))),
        limit_min_c=order.min_temp_c,
        limit_max_c=order.max_temp_c,
        lat=lat,
        lng=lng,
    )
    session.add(incident)
    await session.commit()
    await events.publish(
        INCIDENTS_OPENED,
        IncidentsOpened(
            items=[
                OpenedItem(
                    incident_id=incident.id,
                    type=kind.value,
                    vehicle_id=incident.vehicle_id,
                    sensor_id=incident.sensor_id,
                    order_id=incident.order_id,
                )
            ]
        ),
    )
    return incident


async def open_offline(session: AsyncSession, event: SensorsOfflineDetected) -> list[Incident]:
    """One offline incident per sensor found offline in a check run (unless one is unresolved)."""
    opened: list[Incident] = []
    for item in event.items:
        if item.vehicle_id is None:
            continue
        if await repository.unresolved(session, item.sensor_id, IncidentType.OFFLINE):
            continue
        order = await orders_service.carried_order(session, item.vehicle_id)
        lat, lng = await _position(session, item.vehicle_id)
        incident = Incident(
            sensor_id=item.sensor_id,
            vehicle_id=item.vehicle_id,
            order_id=order.id if order else None,
            type=IncidentType.OFFLINE,
            status=IncidentStatus.OPEN,
            opened_at=event.detected_at,
            offline_period_id=item.offline_period_id,
            limit_min_c=order.min_temp_c if order else None,
            limit_max_c=order.max_temp_c if order else None,
            lat=lat,
            lng=lng,
        )
        session.add(incident)
        opened.append(incident)
    await session.commit()
    if opened:
        await events.publish(
            INCIDENTS_OPENED,
            IncidentsOpened(
                items=[
                    OpenedItem(
                        incident_id=i.id,
                        type=i.type.value,
                        vehicle_id=i.vehicle_id,
                        sensor_id=i.sensor_id,
                        order_id=i.order_id,
                    )
                    for i in opened
                ],
                grouped=True,
            ),
        )
    return opened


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
            sensor_id=i.sensor_id,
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
            offline_period_id=i.offline_period_id,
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
