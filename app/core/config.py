"""Application settings, read from environment variables and `.env`."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# Development defaults; production refuses to start with them (see `app.main._check_settings`).
DEFAULT_DATABASE_URL = "postgresql+asyncpg://kulmax:kulmax@localhost:5432/kulmax"
DEFAULT_JWT_SECRET = "change-me"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"

    database_url: str = DEFAULT_DATABASE_URL
    test_database_url: str = "postgresql+asyncpg://kulmax:kulmax@localhost:5432/kulmax_test"

    jwt_secret: str = DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    refresh_token_days: int = 7
    client_access_token_minutes: int = 15
    client_refresh_token_days: int = 30

    # Staff operations app (:3000) and website / client portal (:3001).
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]
    # Base URL of the client portal, used to build links in client emails.
    client_portal_url: str = "http://localhost:3001"
    # Until email sending exists (Phase 6): write client emails (verify / reset links) to the API
    # log. Always on in development; turn on in production only while no email provider is set.
    print_client_emails: bool = False
    business_timezone: str = "Africa/Kigali"
    # Uploaded files (expense receipts). A Docker volume in production (/app/uploads).
    uploads_dir: str = "uploads"

    # Interactive API docs (/docs, /redoc, /openapi.json). Always on outside production; in
    # production only when this is true.
    expose_docs: bool = False

    # Staff operations app, used to build links in staff WhatsApp alerts.
    staff_app_url: str = "http://localhost:3000"

    # WhatsApp alerts (notifications.md, Phase 6a). `fake` logs and stores messages instead of
    # sending (development, tests); `openwa` sends through the self-hosted OpenWA gateway.
    whatsapp_backend: Literal["fake", "openwa"] = "fake"
    openwa_url: str = "http://openwa:2785"
    openwa_api_key: str = ""
    openwa_session: str = "kulmax"
    # Never two WhatsApp messages closer than this (protects the number from being banned).
    whatsapp_send_gap_seconds: float = 4.0

    # Email (notifications.md "Sending email"). `fake` records emails instead of sending
    # (development, tests); `smtp` sends through a mailbox, e.g. Titan (Hostinger):
    # smtp.titan.email, port 465 with `ssl` (or 587 with `starttls`).
    email_backend: Literal["fake", "smtp"] = "fake"
    smtp_host: str = "smtp.titan.email"
    smtp_port: int = 465
    smtp_security: Literal["ssl", "starttls"] = "ssl"
    smtp_username: str = ""
    smtp_password: str = ""
    # Sender shown to recipients; the address defaults to SMTP_USERNAME (Titan only accepts the
    # mailbox's own address or one of its aliases).
    email_from: str = ""
    email_from_name: str = "Kulmax"
    # Logo in emails: a public https address of the image. Empty = STAFF_APP_URL/kulmax-logo.png
    # when that is https (production); otherwise (localhost) the logo is embedded in the email.
    email_logo_url: str = ""

    seed_admin_password: str = ""
    # Password for the demo accounts created by `tasks.py seed-demo` (development only).
    seed_demo_password: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
