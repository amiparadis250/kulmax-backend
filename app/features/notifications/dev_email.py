"""Development-only stand-in for client emails (clients.md rule 16).

Until `notifications` sends real email (Phase 6), the API prints each client email (to, subject,
link) to its console so signup verification and password reset can be tried by hand.
Registered only when `APP_ENV=development` (see `app.main`), never in test or production, so
tokens are not printed anywhere else.
"""

from app.core import events
from app.core.config import Settings
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
    PasswordResetRequested,
    SignupExistingEmail,
    VerificationRequested,
)

_portal_url = "http://localhost:3001"
_enabled = False


def show(to: str, subject: str, body: str) -> None:
    """Print an email queued by another handler (development only; a no-op otherwise)."""
    if _enabled:
        _print(to, subject, body)


def _print(to: str, subject: str, body: str) -> None:
    line = "-" * 72
    print(f"\n{line}\n[dev email] To: {to}\nSubject: {subject}\n\n{body}\n{line}\n", flush=True)


async def _on_verification(event: VerificationRequested) -> None:
    if event.code is not None:
        body = f"Hello {event.full_name},\nYour confirmation code: {event.code}"
        _print(event.email, f"{event.code} is your Kulmax confirmation code", body)
        return
    link = f"{_portal_url}/verify-email?token={event.token}"
    _print(event.email, "Confirm your new email for Kulmax", f"Hello {event.full_name},\n{link}")


async def _on_reset(event: PasswordResetRequested) -> None:
    link = f"{_portal_url}/reset-password?token={event.token}"
    _print(event.email, "Reset your Kulmax password", f"Hello {event.full_name},\n{link}")


async def _on_existing(event: SignupExistingEmail) -> None:
    _print(
        event.email,
        "You already have a Kulmax account",
        f"Hello {event.full_name},\nSign in at {_portal_url}/login or reset your password there.",
    )


def register_dev_email_printer(settings: Settings) -> None:
    global _portal_url, _enabled
    _portal_url = settings.client_portal_url.rstrip("/")
    _enabled = True
    events.subscribe(VERIFICATION_REQUESTED)(_on_verification)
    events.subscribe(PASSWORD_RESET_REQUESTED)(_on_reset)
    events.subscribe(SIGNUP_EXISTING_EMAIL)(_on_existing)
