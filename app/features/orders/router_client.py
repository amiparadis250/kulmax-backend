from fastapi import APIRouter

from app.core.errors import ERROR_RESPONSES

router = APIRouter(prefix="/orders", tags=["client-orders"], responses=ERROR_RESPONSES)

# Not implemented yet. See docs/specs/orders.md.
