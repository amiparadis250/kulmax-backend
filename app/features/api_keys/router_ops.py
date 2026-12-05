"""API keys for the hardware gateway, mounted under `/api/v1/ops` (admin only)."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUser, require_roles
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES
from app.core.roles import ADMINS
from app.features.api_keys import service
from app.features.api_keys.schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyRead

router = APIRouter(prefix="/api-keys", tags=["ops-api-keys"], responses=ERROR_RESPONSES)


@router.get("", response_model=list[ApiKeyRead], dependencies=[Depends(require_roles(*ADMINS))])
async def list_keys(session: AsyncSession = Depends(get_session)) -> list[ApiKeyRead]:
    return [ApiKeyRead.model_validate(k) for k in await service.list_keys(session)]


@router.post("", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_key(
    data: ApiKeyCreate,
    user: CurrentUser = Depends(require_roles(*ADMINS)),
    session: AsyncSession = Depends(get_session),
) -> ApiKeyCreated:
    row, key = await service.create_key(session, data, user.id)
    return ApiKeyCreated(**ApiKeyRead.model_validate(row).model_dump(), key=key)


@router.post(
    "/{key_id}/revoke", response_model=ApiKeyRead, dependencies=[Depends(require_roles(*ADMINS))]
)
async def revoke_key(key_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> ApiKeyRead:
    return ApiKeyRead.model_validate(await service.revoke(session, key_id))
