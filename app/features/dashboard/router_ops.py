"""The staff home screen, mounted under `/api/v1/ops`. See docs/specs/dashboard.md."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.roles import ALL_ROLES
from app.features.dashboard import service
from app.features.dashboard.schemas import DashboardRead

router = APIRouter(prefix="/dashboard", tags=["ops-dashboard"], responses=ERROR_RESPONSES)


@router.get("", response_model=DashboardRead)
async def dashboard(
    user: CurrentUser = Depends(require_roles(*ALL_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> DashboardRead:
    """Order counts, new portal orders; sales (admin, accountant); trucks and open incidents
    (admin, staff). Sections a role may not see are null."""
    return await service.get_dashboard(session, user)
