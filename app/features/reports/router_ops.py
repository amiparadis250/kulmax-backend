"""Reports (docs/specs/reports.md): JSON only; the operations app builds CSV from the rows."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.roles import FINANCE, MANAGERS
from app.features.incidents.models import IncidentStatus, IncidentType
from app.features.orders.models import OrderStatus, ServiceType
from app.features.reports import service
from app.features.reports.schemas import (
    Bucket,
    IncidentsReport,
    OfflinePeriodsReport,
    OrdersReport,
    SalesReport,
    TemperatureReport,
)
from app.features.sales.models import PaymentMethod

router = APIRouter(prefix="/reports", tags=["ops-reports"], responses=ERROR_RESPONSES)

FROM = Query(alias="from", description="First Kigali day, inclusive")
TO = Query(None, description="Last Kigali day, inclusive (default: today)")


@router.get("/orders", response_model=OrdersReport)
async def orders_report(
    from_: date = FROM,
    to: date | None = TO,
    status: OrderStatus | None = None,
    service_type: ServiceType | None = None,
    vehicle_id: uuid.UUID | None = None,
    _: CurrentUser = Depends(require_roles(*MANAGERS)),
    session: AsyncSession = Depends(get_session),
) -> OrdersReport:
    return await service.orders_report(
        session,
        service.period(from_, to),
        status=status,
        service_type=service_type,
        vehicle_id=vehicle_id,
    )


@router.get("/sales", response_model=SalesReport)
async def sales_report(
    from_: date = FROM,
    to: date | None = TO,
    vehicle_id: uuid.UUID | None = None,
    payment_method: PaymentMethod | None = None,
    _: CurrentUser = Depends(require_roles(*FINANCE)),
    session: AsyncSession = Depends(get_session),
) -> SalesReport:
    return await service.sales_report(
        session, service.period(from_, to), vehicle_id=vehicle_id, payment_method=payment_method
    )


@router.get("/incidents", response_model=IncidentsReport)
async def incidents_report(
    from_: date = FROM,
    to: date | None = TO,
    type: IncidentType | None = None,
    status: list[IncidentStatus] | None = Query(None),
    vehicle_id: uuid.UUID | None = None,
    _: CurrentUser = Depends(require_roles(*MANAGERS)),
    session: AsyncSession = Depends(get_session),
) -> IncidentsReport:
    return await service.incidents_report(
        session,
        service.period(from_, to),
        incident_type=type,
        statuses=status,
        vehicle_id=vehicle_id,
    )


@router.get("/temperatures", response_model=TemperatureReport)
async def temperature_report(
    vehicle_id: uuid.UUID,
    from_: date = FROM,
    to: date | None = TO,
    bucket: Bucket = "1h",
    _: CurrentUser = Depends(require_roles(*MANAGERS)),
    session: AsyncSession = Depends(get_session),
) -> TemperatureReport:
    return await service.temperature_report(session, service.period(from_, to), vehicle_id, bucket)


@router.get("/offline-periods", response_model=OfflinePeriodsReport)
async def offline_periods_report(
    from_: date = FROM,
    to: date | None = TO,
    vehicle_id: uuid.UUID | None = None,
    _: CurrentUser = Depends(require_roles(*MANAGERS)),
    session: AsyncSession = Depends(get_session),
) -> OfflinePeriodsReport:
    return await service.offline_periods_report(
        session, service.period(from_, to), vehicle_id=vehicle_id
    )
