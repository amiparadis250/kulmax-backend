"""Sales, mounted under `/api/v1/ops`. Admin and accountant only (ADR 0007/0009)."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.pagination import Page, PageParams, page_params
from app.core.roles import ALL_ROLES, FINANCE
from app.features.orders import service as orders_service
from app.features.sales import service
from app.features.sales.models import PaymentMethod
from app.features.sales.repository import SaleFilters
from app.features.sales.schemas import (
    SaleCategoryCreate,
    SaleCategoryRead,
    SaleCategoryUpdate,
    SaleCreate,
    SalePage,
    SaleRead,
    SaleUpdate,
)

router = APIRouter(tags=["ops-sales"], responses=ERROR_RESPONSES)


@router.get("/sales", response_model=SalePage, dependencies=[Depends(require_roles(*FINANCE))])
async def list_sales(
    params: PageParams = Depends(page_params),
    from_: date | None = Query(None, alias="from", description="Sale date on or after"),
    to: date | None = Query(None, description="Sale date on or before"),
    vehicle_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
    payment_method: PaymentMethod | None = None,
    category_id: uuid.UUID | None = None,
    client_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
) -> SalePage:
    return await service.list_sales(
        session,
        params,
        SaleFilters(
            date_from=from_,
            date_to=to,
            vehicle_id=vehicle_id,
            order_id=order_id,
            payment_method=payment_method,
            category_id=category_id,
            client_id=client_id,
        ),
    )


@router.post("/sales", response_model=SaleRead, status_code=status.HTTP_201_CREATED)
async def record_sale(
    data: SaleCreate,
    user: CurrentUser = Depends(require_roles(*FINANCE)),
    session: AsyncSession = Depends(get_session),
) -> SaleRead:
    sale = await service.record_sale(session, user, data)
    return (await service.to_read(session, [sale]))[0]


@router.get(
    "/sales/{sale_id}", response_model=SaleRead, dependencies=[Depends(require_roles(*FINANCE))]
)
async def get_sale(sale_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> SaleRead:
    return (await service.to_read(session, [await service.get_sale(session, sale_id)]))[0]


@router.patch("/sales/{sale_id}", response_model=SaleRead)
async def update_sale(
    sale_id: uuid.UUID,
    data: SaleUpdate,
    user: CurrentUser = Depends(require_roles(*FINANCE)),
    session: AsyncSession = Depends(get_session),
) -> SaleRead:
    """Correct a wrong sale (owner decision 2026-12-02); records who edited it and when."""
    sale = await service.update_sale(session, user, sale_id, data)
    return (await service.to_read(session, [sale]))[0]


# --- categories (whoever records sales manages them; owner, 2026-12-06) -------------------------

FINANCE_ONLY = [Depends(require_roles(*FINANCE))]


@router.get("/sale-categories", response_model=list[SaleCategoryRead], dependencies=FINANCE_ONLY)
async def list_categories(
    include_inactive: bool = False, session: AsyncSession = Depends(get_session)
) -> list[SaleCategoryRead]:
    """Categories by name, with how many sales use each. Inactive ones only when asked."""
    return await service.list_categories(session, include_inactive=include_inactive)


@router.post(
    "/sale-categories",
    response_model=SaleCategoryRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=FINANCE_ONLY,
)
async def create_category(
    data: SaleCategoryCreate, session: AsyncSession = Depends(get_session)
) -> SaleCategoryRead:
    return await service.create_category(session, data)


@router.patch(
    "/sale-categories/{category_id}", response_model=SaleCategoryRead, dependencies=FINANCE_ONLY
)
async def update_category(
    category_id: uuid.UUID, data: SaleCategoryUpdate, session: AsyncSession = Depends(get_session)
) -> SaleCategoryRead:
    """Rename, or deactivate (`is_active: false`): it stays on old sales, can't be chosen."""
    return await service.update_category(session, category_id, data)


# Everyone who can see the order sees its payments (the order page's Payment card).
@router.get(
    "/orders/{order_id}/payments",
    response_model=Page[SaleRead],
    tags=["ops-orders"],
    dependencies=[Depends(require_roles(*ALL_ROLES))],
)
async def order_payments(
    order_id: uuid.UUID,
    params: PageParams = Depends(page_params),
    session: AsyncSession = Depends(get_session),
) -> Page[SaleRead]:
    await orders_service.get_order(session, order_id)
    sales, total = await service.list_for_order(session, order_id, params)
    return Page(
        items=await service.to_read(session, sales),
        total=total,
        page=params.page,
        limit=params.limit,
    )
