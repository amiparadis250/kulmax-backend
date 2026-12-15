"""API entry point: `uvicorn app.main:app`.

Two audiences (ADR 0006): staff routers are mounted under `/api/v1/ops`, client routers under
`/api/v1/client`, device ingest under `/api/v1/ingest`.
"""

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DEFAULT_DATABASE_URL, DEFAULT_JWT_SECRET, Settings, get_settings
from app.core.db import get_session
from app.core.errors import AppError, ErrorResponse, register_error_handlers
from app.features.api_keys.router_ops import router as api_keys_ops
from app.features.auth.router_ops import router as auth_ops
from app.features.clients.router_client import router as clients_client
from app.features.clients.router_ops import router as clients_ops
from app.features.dashboard.router_ops import router as dashboard_ops
from app.features.finance.router_ops import router as finance_ops
from app.features.incidents.router_ops import router as incidents_ops
from app.features.inquiries.router_client import router as inquiries_client
from app.features.inquiries.router_ops import router as inquiries_ops
from app.features.notifications.router_ops import router as notifications_ops
from app.features.order_messages.router_client import router as order_messages_client
from app.features.order_messages.router_ops import router as order_messages_ops
from app.features.orders.router_client import router as orders_client
from app.features.orders.router_ops import router as orders_ops
from app.features.readings.router_ops import ingest_router
from app.features.readings.router_ops import router as readings_ops
from app.features.reports.router_ops import router as reports_ops
from app.features.sales.router_client import router as sales_client
from app.features.sales.router_ops import router as sales_ops
from app.features.tracking.router_ops import router as tracking_ops
from app.features.users.router_ops import router as users_ops
from app.features.vehicles.router_ops import router as vehicles_ops

OPS_PREFIX = "/api/v1/ops"
CLIENT_PREFIX = "/api/v1/client"
INGEST_PREFIX = "/api/v1/ingest"

OPS_ROUTERS: tuple[APIRouter, ...] = (
    auth_ops,
    users_ops,
    clients_ops,
    vehicles_ops,
    api_keys_ops,
    readings_ops,
    tracking_ops,
    incidents_ops,
    notifications_ops,
    orders_ops,
    order_messages_ops,
    sales_ops,
    finance_ops,
    reports_ops,
    dashboard_ops,
    inquiries_ops,
)

CLIENT_ROUTERS: tuple[APIRouter, ...] = (
    clients_client,
    orders_client,
    order_messages_client,
    sales_client,
    inquiries_client,
)


class HealthResponse(BaseModel):
    status: str
    database: str


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"


def _is_secure_origin(origin: str) -> bool:
    """https, or plain http on this machine only (the local production-mode test)."""
    if origin.startswith("https://"):
        return True
    host = urlsplit(origin).hostname or ""
    return origin.startswith("http://") and (host == "localhost" or host.endswith(".localhost"))


def _check_settings(settings: Settings) -> None:
    """Refuse to start in production with development defaults or missing secrets."""
    if settings.app_env != "production":
        return
    problems = []
    if settings.database_url == DEFAULT_DATABASE_URL:
        problems.append("DATABASE_URL must be set")
    if settings.jwt_secret == DEFAULT_JWT_SECRET or len(settings.jwt_secret) < 32:
        problems.append("JWT_SECRET must be set to a random value of 32+ chars")
    if not settings.cors_origins or not all(map(_is_secure_origin, settings.cors_origins)):
        problems.append("CORS_ORIGINS must list the https:// addresses of the apps")
    if settings.email_backend == "smtp" and not (
        settings.smtp_host and settings.smtp_username and settings.smtp_password
    ):
        problems.append("EMAIL_BACKEND=smtp needs SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD")
    if problems:
        raise RuntimeError("Invalid production settings: " + "; ".join(problems))


def _docs_enabled(settings: Settings) -> bool:
    return settings.app_env != "production" or settings.expose_docs


def _log_to_console() -> None:
    """Show the app's own INFO logs (e.g. "Email sent: ...") next to uvicorn's. Message text
    and tokens are never logged, only subjects, addresses and errors."""
    app_logger = logging.getLogger("app")
    if app_logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:     [%(name)s] %(message)s"))
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    _check_settings(settings)
    _log_to_console()

    docs = _docs_enabled(settings)
    app = FastAPI(
        title="Kulmax API",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        version="0.2.0",
        description=(
            "Kulmax transport: client portal (`/api/v1/client`) and operations "
            "(`/api/v1/ops`): orders, sales, cold-chain temperature monitoring and alerts."
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_error_handlers(app)

    @app.get(
        "/health",
        response_model=HealthResponse,
        tags=["health"],
        responses={503: {"model": ErrorResponse}},
    )
    async def health(session: AsyncSession = Depends(get_session)) -> HealthResponse:
        try:
            await session.execute(text("SELECT 1"))
        except Exception as exc:
            raise ServiceUnavailableError(
                "Database unavailable", code="database_unavailable"
            ) from exc
        return HealthResponse(status="ok", database="ok")

    for router in OPS_ROUTERS:
        app.include_router(router, prefix=OPS_PREFIX)
    for router in CLIENT_ROUTERS:
        app.include_router(router, prefix=CLIENT_PREFIX)
    app.include_router(ingest_router, prefix=INGEST_PREFIX)

    if settings.app_env == "development" or settings.print_client_emails:
        # Until `notifications` sends real email: print client emails (verify / reset links).
        from app.features.notifications.dev_email import register_dev_email_printer

        register_dev_email_printer(settings)

    return app


app = create_app()
