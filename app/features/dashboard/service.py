"""Business rules for `dashboard`; the only module other features may call.

Owns no tables: reads through the other features' services (docs/specs/dashboard.md).
"""

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser
from app.core.pagination import PageParams
from app.core.roles import FINANCE, OPERATIONS
from app.core.time import business_today, utcnow
from app.features.dashboard.schemas import DashboardRead, TileState, VehicleTile
from app.features.incidents import service as incidents_service
from app.features.incidents.models import IncidentType
from app.features.orders import service as orders_service
from app.features.orders.models import OrderSource, OrderStatus
from app.features.readings import service as readings_service
from app.features.sales import service as sales_service
from app.features.sales.repository import SaleFilters

RECENT_SALES = 10
NEW_CLIENT_ORDERS = 20


async def _tiles(session: AsyncSession, active: list) -> list[VehicleTile]:  # type: ignore[type-arg]
    settings = await incidents_service.get_settings(session)
    stale = timedelta(minutes=settings.no_data_minutes)
    now = utcnow()
    with_incident = {i.vehicle_id for i in active}
    offline = {i.vehicle_id for i in active if i.type == IncidentType.OFFLINE}
    tiles = []
    for truck in await readings_service.latest(session):
        order = await orders_service.carried_order(session, truck.vehicle_id)
        low = float(order.min_temp_c) if order and order.min_temp_c is not None else None
        high = float(order.max_temp_c) if order and order.max_temp_c is not None else None
        temp = truck.temperature_c
        state: TileState = "normal"
        if not truck.in_service:
            state = "not_in_service"
        elif truck.vehicle_id in offline or (
            truck.measured_at is not None and order is not None and now - truck.measured_at > stale
        ):
            state = "offline"
        elif temp is None:
            state = "no_data"
        elif high is not None and temp > high:
            state = "high"
        elif low is not None and temp < low:
            state = "low"
        tiles.append(
            VehicleTile(
                vehicle_id=truck.vehicle_id,
                plate=truck.plate,
                in_service=truck.in_service,
                order_id=order.id if order else None,
                order_reference=order.reference if order else None,
                min_temp_c=low,
                max_temp_c=high,
                temperature_c=temp,
                measured_at=truck.measured_at,
                state=state,
                has_active_incident=truck.vehicle_id in with_incident,
            )
        )
    return tiles


async def get_dashboard(session: AsyncSession, user: CurrentUser) -> DashboardRead:
    fleet = user.role in OPERATIONS
    money = user.role in FINANCE

    counts = await orders_service.dashboard_counts(session)
    pending, _ = await orders_service.list_ops_orders(
        session,
        PageParams(page=1, limit=NEW_CLIENT_ORDERS),
        orders_service.OpsListQuery(
            statuses=(OrderStatus.PENDING,), source=OrderSource.CLIENT_PORTAL
        ),
    )
    new_client_orders = await orders_service.to_ops_list(session, pending)

    recent_sales = sales_today = None
    if money:
        recent_sales = (
            await sales_service.list_sales(
                session, PageParams(page=1, limit=RECENT_SALES), SaleFilters()
            )
        ).items
        today = business_today()
        sales_today = (
            await sales_service.list_sales(
                session, PageParams(page=1, limit=1), SaleFilters(date_from=today, date_to=today)
            )
        ).total_amount

    vehicles = incidents = None
    if fleet:
        active = list(await incidents_service.active(session))
        incidents = await incidents_service.to_read(session, active)
        vehicles = await _tiles(session, active)

    await session.commit()
    return DashboardRead(
        orders_by_status=counts,
        new_client_orders=new_client_orders,
        recent_sales=recent_sales,
        sales_today_total=sales_today,
        vehicles=vehicles,
        active_incidents=incidents,
        generated_at=utcnow(),
    )
