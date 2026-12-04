"""Business rules for `reports` (docs/specs/reports.md): read-only aggregations.

Owns no tables: every row comes from another feature's service. Dates are Kigali business days,
inclusive; `to` defaults to today.
"""

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BusinessRuleError
from app.core.pagination import PageParams
from app.core.time import business_day_start_utc, business_today, utcnow
from app.features.incidents import service as incidents_service
from app.features.incidents.models import IncidentStatus, IncidentType
from app.features.orders import service as orders_service
from app.features.orders.models import OrderStatus, ServiceType
from app.features.readings import service as readings_service
from app.features.reports.schemas import (
    Bucket,
    IncidentsReport,
    OfflinePeriodRow,
    OfflinePeriodsReport,
    OfflineVehicleTotal,
    OrdersReport,
    OrdersReportRow,
    PaymentMethodTotal,
    SalesReport,
    TemperatureBucket,
    TemperatureReport,
    VehicleTotal,
)
from app.features.sales import service as sales_service
from app.features.sales.models import PaymentMethod
from app.features.sensors import service as sensors_service
from app.features.sensors.schemas import OfflinePeriodRead
from app.features.vehicles import service as vehicles_service

MAX_DAYS = 366
ROW_LIMIT = 10_000  # a safety cap per report; far above a year of Kulmax activity
BUCKET_SIZES: dict[str, timedelta | None] = {
    "raw": None,
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "1d": timedelta(days=1),
}


@dataclass(frozen=True)
class Period:
    first_day: date
    last_day: date

    @property
    def start(self) -> datetime:
        """Kigali midnight starting `first_day`, in UTC (inclusive)."""
        return business_day_start_utc(self.first_day)

    @property
    def end(self) -> datetime:
        """Kigali midnight after `last_day`, in UTC (exclusive)."""
        return business_day_start_utc(self.last_day + timedelta(days=1))


def period(first_day: date, last_day: date | None) -> Period:
    """Validate `from` / `to` (inclusive Kigali days; `to` defaults to today)."""
    last = last_day or business_today()
    if first_day > last:
        raise BusinessRuleError(
            "`from` must be on or before `to`.",
            code="invalid_range",
            details={"fields": {"from": "Must be on or before `to`"}},
        )
    if (last - first_day).days + 1 > MAX_DAYS:
        raise BusinessRuleError(
            f"A report covers at most {MAX_DAYS} days.",
            code="range_too_long",
            details={"fields": {"to": f"At most {MAX_DAYS} days after `from`"}},
        )
    return Period(first_day, last)


def _minutes(values: list[float]) -> int | None:
    return round(sum(values) / len(values)) if values else None


async def orders_report(
    session: AsyncSession,
    span: Period,
    *,
    status: OrderStatus | None = None,
    service_type: ServiceType | None = None,
    vehicle_id: uuid.UUID | None = None,
) -> OrdersReport:
    """Orders created in the period, newest first, with counts by status and service type."""
    orders, _ = await orders_service.list_ops_orders(
        session,
        PageParams(page=1, limit=ROW_LIMIT),
        orders_service.OpsListQuery(
            statuses=(status,) if status else (),
            service_type=service_type,
            vehicle_id=vehicle_id,
            created_from=span.first_day,
            created_to=span.last_day,
        ),
    )
    listed = await orders_service.to_ops_list(session, orders)
    rows = [
        OrdersReportRow(
            **item.model_dump(),
            confirmed_at=order.confirmed_at,
            dispatched_at=order.dispatched_at,
            rejected_at=order.rejected_at,
            cancelled_at=order.cancelled_at,
            rejection_reason=order.rejection_reason,
        )
        for item, order in zip(listed, orders, strict=True)
    ]
    by_status = Counter(r.status.value for r in rows)
    by_service = Counter(r.service_type.value for r in rows)
    return OrdersReport(
        rows=rows,
        counts_by_status={s.value: by_status[s.value] for s in OrderStatus},
        counts_by_service_type={t.value: by_service[t.value] for t in ServiceType},
    )


async def sales_report(
    session: AsyncSession,
    span: Period,
    *,
    vehicle_id: uuid.UUID | None = None,
    payment_method: PaymentMethod | None = None,
) -> SalesReport:
    """Sales dated in the period with totals by truck, by payment method and overall."""
    rows = await sales_service.sales_between(
        session,
        date_from=span.first_day,
        date_to=span.last_day,
        vehicle_id=vehicle_id,
        payment_method=payment_method,
        limit=ROW_LIMIT,
    )
    by_vehicle: dict[uuid.UUID, VehicleTotal] = {}
    by_method: defaultdict[PaymentMethod, float] = defaultdict(float)
    for sale in rows:
        if sale.vehicle_id is not None:
            entry = by_vehicle.setdefault(
                sale.vehicle_id,
                VehicleTotal(vehicle_id=sale.vehicle_id, plate=sale.vehicle_plate or "", total=0),
            )
            entry.total += sale.amount
        by_method[sale.payment_method] += sale.amount
    return SalesReport(
        rows=rows,
        totals_by_vehicle=sorted(by_vehicle.values(), key=lambda v: -v.total),
        totals_by_payment_method=sorted(
            (PaymentMethodTotal(payment_method=m, total=t) for m, t in by_method.items()),
            key=lambda m: -m.total,
        ),
        grand_total=sum(s.amount for s in rows),
    )


async def incidents_report(
    session: AsyncSession,
    span: Period,
    *,
    incident_type: IncidentType | None = None,
    statuses: list[IncidentStatus] | None = None,
    vehicle_id: uuid.UUID | None = None,
) -> IncidentsReport:
    """Incidents opened in the period, counts by type, mean minutes to acknowledge / resolve."""
    rows = await incidents_service.incidents_between(
        session,
        start=span.start,
        end=span.end,
        incident_type=incident_type,
        statuses=statuses or (),
        vehicle_id=vehicle_id,
        limit=ROW_LIMIT,
    )
    by_type = Counter(r.type.value for r in rows)
    return IncidentsReport(
        rows=rows,
        counts_by_type={t.value: by_type[t.value] for t in IncidentType},
        mean_minutes_to_acknowledge=_minutes(
            [
                (r.acknowledged_at - r.opened_at).total_seconds() / 60
                for r in rows
                if r.acknowledged_at
            ]
        ),
        mean_minutes_to_resolve=_minutes(
            [(r.resolved_at - r.opened_at).total_seconds() / 60 for r in rows if r.resolved_at]
        ),
    )


async def temperature_report(
    session: AsyncSession, span: Period, vehicle_id: uuid.UUID, bucket: Bucket
) -> TemperatureReport:
    """The truck's readings in the period, min / avg / max / count per bucket.

    Buckets are aligned on Kigali midnight, so `1d` buckets are business days."""
    await vehicles_service.get_vehicle(session, vehicle_id)  # 404 for an unknown truck
    rows = await readings_service.temperature_buckets(
        session,
        vehicle_id,
        start=span.start,
        end=span.end,
        size=BUCKET_SIZES[bucket],
        origin=span.start,
    )
    return TemperatureReport(
        vehicle_id=vehicle_id,
        bucket=bucket,
        buckets=[
            TemperatureBucket(bucket_start=at, min=low, avg=mean, max=high, count=count)
            for at, low, mean, high, count in rows
        ],
    )


async def offline_periods_report(
    session: AsyncSession, span: Period, *, vehicle_id: uuid.UUID | None = None
) -> OfflinePeriodsReport:
    """Sensor offline periods that started in the period, total offline time per truck.

    A period still open counts until now."""
    periods = await sensors_service.offline_periods_between(
        session, start=span.start, end=span.end, vehicle_id=vehicle_id, limit=ROW_LIMIT
    )
    plates = await vehicles_service.plates_by_ids(
        session, {p.vehicle_id for p in periods if p.vehicle_id is not None}
    )
    now = utcnow()
    rows: list[OfflinePeriodRow] = []
    totals: dict[uuid.UUID, OfflineVehicleTotal] = {}
    for p in periods:
        base = OfflinePeriodRead.model_validate(p)
        if base.duration_seconds is None:
            base.duration_seconds = max(0, int((now - base.started_at).total_seconds()))
        plate = plates.get(p.vehicle_id) if p.vehicle_id else None
        rows.append(OfflinePeriodRow(**base.model_dump(), vehicle_plate=plate))
        if p.vehicle_id is not None:
            entry = totals.setdefault(
                p.vehicle_id,
                OfflineVehicleTotal(vehicle_id=p.vehicle_id, plate=plate or "", total_seconds=0),
            )
            entry.total_seconds += base.duration_seconds
    return OfflinePeriodsReport(
        rows=rows, totals_by_vehicle=sorted(totals.values(), key=lambda v: -v.total_seconds)
    )
