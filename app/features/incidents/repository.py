"""DB queries for `incidents`. Only `incidents.service` may import this module."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.incidents.models import (
    Incident,
    IncidentSettings,
    IncidentStatus,
    IncidentType,
)


@dataclass(frozen=True)
class IncidentFilters:
    statuses: Sequence[IncidentStatus] = ()
    type: IncidentType | None = None
    vehicle_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    start: datetime | None = None
    end: datetime | None = None


def _where(f: IncidentFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if f.statuses:
        where.append(Incident.status.in_(list(f.statuses)))
    if f.type is not None:
        where.append(Incident.type == f.type)
    if f.vehicle_id is not None:
        where.append(Incident.vehicle_id == f.vehicle_id)
    if f.order_id is not None:
        where.append(Incident.order_id == f.order_id)
    if f.start is not None:
        where.append(Incident.opened_at >= f.start)
    if f.end is not None:
        where.append(Incident.opened_at < f.end)
    return where


async def list_incidents(
    session: AsyncSession, f: IncidentFilters, *, offset: int, limit: int
) -> tuple[Sequence[Incident], int]:
    where = _where(f)
    total = await session.scalar(select(func.count()).select_from(Incident).where(*where))
    result = await session.execute(
        select(Incident)
        .where(*where)
        .order_by(Incident.opened_at.desc(), Incident.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def get(
    session: AsyncSession, incident_id: uuid.UUID, *, lock: bool = False
) -> Incident | None:
    query = (
        select(Incident).where(Incident.id == incident_id).execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def unresolved(
    session: AsyncSession, vehicle_id: uuid.UUID, type_: IncidentType
) -> Incident | None:
    result = await session.execute(
        select(Incident)
        .where(
            Incident.vehicle_id == vehicle_id,
            Incident.type == type_,
            Incident.status != IncidentStatus.RESOLVED,
        )
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def unresolved_for_vehicle(
    session: AsyncSession, vehicle_id: uuid.UUID
) -> Sequence[Incident]:
    result = await session.execute(
        select(Incident)
        .where(Incident.vehicle_id == vehicle_id, Incident.status != IncidentStatus.RESOLVED)
        .with_for_update()
    )
    return result.scalars().all()


async def unresolved_for_order(
    session: AsyncSession, order_id: uuid.UUID, type_: IncidentType
) -> Sequence[Incident]:
    result = await session.execute(
        select(Incident)
        .where(
            Incident.order_id == order_id,
            Incident.type == type_,
            Incident.status != IncidentStatus.RESOLVED,
        )
        .with_for_update()
    )
    return result.scalars().all()


async def settings(session: AsyncSession) -> IncidentSettings:
    """The one settings row, created with the defaults the first time."""
    row = (
        (await session.execute(select(IncidentSettings).order_by(IncidentSettings.created_at)))
        .scalars()
        .first()
    )
    if row is None:
        row = IncidentSettings()
        session.add(row)
        await session.flush()
    return row
