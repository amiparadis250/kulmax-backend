"""Sending email (notifications.md, "Sending email")."""

import smtplib
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events
from app.core.config import get_settings
from app.core.time import utcnow
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
    PasswordResetRequested,
    SignupExistingEmail,
    VerificationRequested,
)
from app.features.notifications import mailer, service
from app.features.notifications.mailer import SmtpSender, fake_sender
from app.features.notifications.models import DeliveryStatus, Notification
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers

TEST_URL = "/api/v1/ops/notifications/email/test"


async def _rows(session: AsyncSession, template: str) -> list[Notification]:
    result = await session.execute(select(Notification).where(Notification.template == template))
    return list(result.scalars().all())


# --- client account emails -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("event_name", "payload", "template", "in_text"),
    [
        (
            VERIFICATION_REQUESTED,
            {"reason": "email_change", "token": "tok-v"},
            "verify_email",
            "/verify-email?token=tok-v",
        ),
        (
            PASSWORD_RESET_REQUESTED,
            {"token": "tok-r"},
            "password_reset",
            "/reset-password?token=tok-r",
        ),
        (SIGNUP_EXISTING_EMAIL, {}, "account_exists", "/login"),
    ],
)
async def test_client_account_emails_are_sent_at_once(
    session: AsyncSession,
    make_client: Any,
    event_name: str,
    payload: dict[str, Any],
    template: str,
    in_text: str,
) -> None:
    client = await make_client()
    event_class = {
        VERIFICATION_REQUESTED: VerificationRequested,
        PASSWORD_RESET_REQUESTED: PasswordResetRequested,
        SIGNUP_EXISTING_EMAIL: SignupExistingEmail,
    }[event_name]

    await events.publish(event_name, event_class(client.id, "new@client.rw", "Aline", **payload))

    [mail] = fake_sender.outbox
    assert mail.to == "new@client.rw"
    assert get_settings().client_portal_url.rstrip("/") + in_text in mail.text
    [row] = await _rows(session, template)
    assert row.status == DeliveryStatus.SENT
    assert row.recipient_client_id == client.id
    assert row.message == "[redacted]"  # links never stay in the log


async def test_client_signup_sends_the_verification_email(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/client/auth/signup",
        json={
            "email": "signup@client.rw",
            "password": "a-long-password-1",
            "full_name": "Sign Up",
            "phone": "+250788123456",
            "type": "individual",
        },
    )
    assert response.status_code in (201, 202), response.text
    assert [m.to for m in fake_sender.outbox] == ["signup@client.rw"]
    mail = fake_sender.outbox[0]
    code = mail.subject.split()[0]
    assert code.isdigit()
    assert len(code) == 6
    assert code in mail.text


# --- the queue ------------------------------------------------------------------------------


async def test_queue_retries_then_gives_up(session: AsyncSession, make_client: Any) -> None:
    client = await make_client()
    entry = await service.queue_client_email(
        session,
        client_id=client.id,
        address="pay@client.rw",
        template="payment_received",
        subject="Payment received",
        message="We received RWF 10,000.",
    )
    fake_sender.fail_with = "Timeout"
    now = utcnow()

    assert await service.send_email_queue(session, now=now) == 0
    await session.refresh(entry)
    assert (entry.status, entry.attempts, entry.error) == (DeliveryStatus.QUEUED, 1, "Timeout")
    # Not due again before a minute has passed.
    assert await service.send_email_queue(session, now=now + timedelta(seconds=30)) == 0
    await session.refresh(entry)
    assert entry.attempts == 1

    await service.send_email_queue(session, now=now + timedelta(minutes=2))
    await service.send_email_queue(session, now=now + timedelta(minutes=4))
    await session.refresh(entry)
    assert (entry.status, entry.attempts) == (DeliveryStatus.FAILED, 3)
    assert entry.message == "We received RWF 10,000."  # not sensitive: kept


async def test_queue_sends_due_emails(session: AsyncSession, make_client: Any) -> None:
    client = await make_client()
    entry = await service.queue_client_email(
        session,
        client_id=client.id,
        address="pay@client.rw",
        template="payment_received",
        subject="Payment received",
        message="Thanks",
    )

    assert await service.send_email_queue(session, now=utcnow() + timedelta(seconds=1)) == 1

    await session.refresh(entry)
    assert entry.status == DeliveryStatus.SENT
    assert entry.sent_at is not None
    assert [m.subject for m in fake_sender.outbox] == ["Payment received"]


# --- admin: status and test email ----------------------------------------------------------


async def test_email_status(client: AsyncClient, admin: User) -> None:
    response = await client.get(
        "/api/v1/ops/notifications/email/status", headers=auth_headers(admin)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "fake"
    assert "password" not in str(body).lower()


async def test_test_email_goes_to_the_admin(
    client: AsyncClient, session: AsyncSession, admin: User
) -> None:
    response = await client.post(TEST_URL, headers=auth_headers(admin))

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "sent"
    assert body["recipient_address"] == admin.email
    assert [m.to for m in fake_sender.outbox] == [admin.email]


async def test_test_email_to_another_address(client: AsyncClient, admin: User) -> None:
    response = await client.post(
        TEST_URL, json={"to": "owner@kulmax.rw"}, headers=auth_headers(admin)
    )
    assert response.status_code == 201
    assert fake_sender.outbox[0].to == "owner@kulmax.rw"


async def test_failed_test_email_shows_the_error_and_is_not_retried(
    client: AsyncClient, admin: User
) -> None:
    fake_sender.fail_with = "The mailbox refused the username or password (SMTP 535)"

    response = await client.post(TEST_URL, headers=auth_headers(admin))

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert "535" in body["error"]


async def test_test_email_is_rate_limited(client: AsyncClient, admin: User) -> None:
    for _ in range(5):
        await client.post(TEST_URL, headers=auth_headers(admin))
    response = await client.post(TEST_URL, headers=auth_headers(admin))
    assert response.status_code == 429


@pytest.mark.parametrize("role", ["staff", "accountant"])
async def test_only_admins_test_email(client: AsyncClient, make_user: MakeUser, role: str) -> None:
    from app.core.roles import Role

    user = await make_user(Role(role))
    assert (await client.post(TEST_URL, headers=auth_headers(user))).status_code == 403
    status = await client.get("/api/v1/ops/notifications/email/status", headers=auth_headers(user))
    assert status.status_code == 403


# --- SMTP sender (no network: smtplib is replaced) ------------------------------------------


class _FakeSmtp:
    instances: ClassVar[list["_FakeSmtp"]] = []
    refuse_login = False

    def __init__(self, host: str, port: int, **kwargs: Any) -> None:
        self.host, self.port, self.kwargs = host, port, kwargs
        self.sent: list[Any] = []
        self.logged_in: tuple[str, str] | None = None
        self.started_tls = False
        _FakeSmtp.instances.append(self)

    def __enter__(self) -> "_FakeSmtp":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def starttls(self, **kwargs: Any) -> None:
        self.started_tls = True

    def login(self, user: str, password: str) -> None:
        if _FakeSmtp.refuse_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        self.logged_in = (user, password)

    def send_message(self, message: Any) -> None:
        self.sent.append(message)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSmtp]:
    _FakeSmtp.instances = []
    _FakeSmtp.refuse_login = False
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", _FakeSmtp)
    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSmtp)
    settings = get_settings()
    for name, value in {
        "smtp_host": "smtp.titan.email",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "smtp_username": "noreply@kulmaxapp.tech",
        "smtp_password": "secret",
        "email_from": "",
        "email_from_name": "Kulmax",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return _FakeSmtp


async def test_smtp_sender_logs_in_and_sends_plain_text(smtp: type[_FakeSmtp]) -> None:
    result = await SmtpSender().send("a@b.rw", "Hello", "Body text")

    assert result.ok
    [server] = smtp.instances
    assert (server.host, server.port) == ("smtp.titan.email", 465)
    assert server.logged_in == ("noreply@kulmaxapp.tech", "secret")
    [message] = server.sent
    assert message["From"] == "Kulmax <noreply@kulmaxapp.tech>"
    assert message["To"] == "a@b.rw"
    assert message["Subject"] == "Hello"
    assert "@kulmaxapp.tech>" in message["Message-ID"]
    assert message.get_content().strip() == "Body text"


async def test_smtp_starttls(smtp: type[_FakeSmtp], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "smtp_security", "starttls")
    monkeypatch.setattr(get_settings(), "smtp_port", 587)

    assert (await SmtpSender().send("a@b.rw", "Hi", "x")).ok
    assert smtp.instances[0].started_tls


async def test_smtp_wrong_password_is_a_clear_error(smtp: type[_FakeSmtp]) -> None:
    smtp.refuse_login = True

    result = await SmtpSender().send("a@b.rw", "Hi", "x")

    assert not result.ok
    assert result.error is not None
    assert "username or password" in result.error


async def test_smtp_unreachable_is_an_error_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError("Connection refused")

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", refuse)

    result = await SmtpSender(timeout=1).send("a@b.rw", "Hi", "x")

    assert not result.ok
    assert result.error is not None
    assert "Connection refused" in result.error


# --- the HTML layout ---------------------------------------------------------------------------


async def test_emails_have_the_branded_html_with_the_code(
    session: AsyncSession, make_client: Any
) -> None:
    client = await make_client()
    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(client.id, "new@client.rw", "Aline", "signup", code="482913"),
    )

    [mail] = fake_sender.outbox
    assert mail.html is not None
    assert "cid:kulmax-logo" in mail.html
    assert "<h1" not in mail.html  # no title: logo, then the message
    assert "Dear Aline," in mail.html
    assert "Use this code to confirm your email (482913)." in mail.html
    assert "Cheers,<br>Kulmax Team" in mail.html
    assert "#8dc63f" in mail.html  # the footer band
    assert "482913" in mail.text  # the plain-text part keeps the code too


def test_html_escapes_text_and_keeps_links() -> None:
    from app.features.notifications.email_html import render

    page = render(
        "password_reset",
        "Reset",
        "Dear <b>Bob</b>,\n\nhttp://portal.test/reset-password?token=a&b=1\n\nKulmax",
    )

    assert "&lt;b&gt;Bob&lt;/b&gt;" in page
    assert 'href="http://portal.test/reset-password?token=a&amp;b=1"' in page
    assert "Kulmax Team" in page


async def test_smtp_sender_attaches_html_and_the_logo(smtp: type["_FakeSmtp"]) -> None:
    result = await SmtpSender().send(
        "a@b.rw", "Hello", "Body text", '<p>Body</p><img src="cid:kulmax-logo">'
    )

    assert result.ok
    [message] = smtp.instances[0].sent
    html_part = message.get_body(("html",))
    assert html_part is not None
    assert "<p>Body</p>" in html_part.get_content()
    [logo] = [p for p in message.walk() if p.get_content_type() == "image/png"]
    assert logo["Content-ID"] == "<kulmax-logo>"
    assert logo.get_content_disposition() == "inline"  # shown in the body, not as "noname"
    assert logo.get_filename() == "kulmax-logo.png"
    assert message.get_body(("plain",)).get_content().strip() == "Body text"


async def test_smtp_sender_attaches_nothing_when_the_logo_is_a_link(
    smtp: type["_FakeSmtp"],
) -> None:
    html = '<img src="https://app.kulmaxapp.tech/kulmax-logo.png">'
    assert (await SmtpSender().send("a@b.rw", "Hello", "Body", html)).ok
    [message] = smtp.instances[0].sent
    assert [p for p in message.walk() if p.get_content_type() == "image/png"] == []


def test_logo_is_linked_from_the_staff_app_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.features.notifications.email_html import logo_src, render

    settings = get_settings()
    monkeypatch.setattr(settings, "email_logo_url", "")
    monkeypatch.setattr(settings, "staff_app_url", "http://localhost:3000")
    assert logo_src() == "cid:kulmax-logo"

    monkeypatch.setattr(settings, "staff_app_url", "https://app.kulmaxapp.tech/")
    assert logo_src() == "https://app.kulmaxapp.tech/kulmax-logo.png"
    assert 'src="https://app.kulmaxapp.tech/kulmax-logo.png"' in render("x", "Hi", "Dear A,")

    monkeypatch.setattr(settings, "email_logo_url", "https://cdn.example/logo.png")
    assert logo_src() == "https://cdn.example/logo.png"
