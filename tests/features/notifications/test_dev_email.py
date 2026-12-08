from collections.abc import Iterator
from typing import Any

import pytest

from app.core import events
from app.core.config import get_settings
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
    PasswordResetRequested,
    VerificationRequested,
)
from app.features.notifications import dev_email
from app.main import create_app


@pytest.fixture
def printer() -> Iterator[None]:
    settings = get_settings().model_copy(update={"client_portal_url": "http://portal.test/"})
    dev_email.register_dev_email_printer(settings)
    yield
    events.unsubscribe(VERIFICATION_REQUESTED, dev_email._on_verification)
    events.unsubscribe(PASSWORD_RESET_REQUESTED, dev_email._on_reset)
    events.unsubscribe(SIGNUP_EXISTING_EMAIL, dev_email._on_existing)


async def test_prints_verify_and_reset_links(
    printer: None, capsys: pytest.CaptureFixture[str], make_client: Any
) -> None:
    client_id = (await make_client()).id
    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(client_id, "a@b.rw", "Aline", "signup", token="tok-1"),
    )
    await events.publish(
        PASSWORD_RESET_REQUESTED,
        PasswordResetRequested(client_id, "a@b.rw", "Aline", token="tok-2"),
    )

    out = capsys.readouterr().out
    assert "http://portal.test/verify-email?token=tok-1" in out
    assert "http://portal.test/reset-password?token=tok-2" in out


async def test_not_registered_outside_development(
    capsys: pytest.CaptureFixture[str], make_client: Any
) -> None:
    # Tests run with APP_ENV=test: creating the app must not register the printer.
    create_app(get_settings().model_copy(update={"app_env": "test"}))
    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(
            (await make_client()).id, "a@b.rw", "Aline", "signup", token="secret"
        ),
    )
    assert "secret" not in capsys.readouterr().out


async def test_print_client_emails_turns_it_on_outside_development(
    capsys: pytest.CaptureFixture[str], make_client: Any
) -> None:
    settings = get_settings().model_copy(
        update={
            "app_env": "production",
            "print_client_emails": True,
            "database_url": "postgresql+asyncpg://kulmax:secret@db:5432/kulmax",
            "jwt_secret": "x" * 40,
            "cors_origins": ["https://app.kulmax.tech"],
        }
    )
    create_app(settings)
    try:
        await events.publish(
            VERIFICATION_REQUESTED,
            VerificationRequested(
                (await make_client()).id, "a@b.rw", "Aline", "signup", token="tok-p"
            ),
        )
        assert "verify-email?token=tok-p" in capsys.readouterr().out
    finally:
        events.unsubscribe(VERIFICATION_REQUESTED, dev_email._on_verification)
        events.unsubscribe(PASSWORD_RESET_REQUESTED, dev_email._on_reset)
        events.unsubscribe(SIGNUP_EXISTING_EMAIL, dev_email._on_existing)
