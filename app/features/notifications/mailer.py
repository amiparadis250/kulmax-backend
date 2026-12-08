"""Email senders behind one `EmailSender` protocol (notifications.md, "Sending email").

`SmtpSender` sends through a mailbox (Titan / Hostinger: smtp.titan.email, 465 SSL); `FakeSender`
(development, tests) keeps the emails in memory instead. Another provider = one new class here.
Each email has a plain-text part and, when given, the branded HTML part (`email_html.py`)
with the logo embedded. No tracking pixels.
"""

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Literal, Protocol

from app.core.config import get_settings
from app.features.notifications.email_html import LOGO_CID, logo_png
from app.features.notifications.whatsapp import SendResult

logger = logging.getLogger(__name__)


class EmailSender(Protocol):
    async def send(
        self, to: str, subject: str, text: str, html: str | None = None
    ) -> SendResult: ...


def sender_address() -> str:
    settings = get_settings()
    return settings.email_from or settings.smtp_username


class SmtpSender:
    """One SMTP connection per email (a few emails an hour: no pool needed). smtplib is blocking,
    so it runs in a thread."""

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    async def send(self, to: str, subject: str, text: str, html: str | None = None) -> SendResult:
        return await asyncio.to_thread(self._send, to, subject, text, html)

    def _send(self, to: str, subject: str, text: str, html: str | None) -> SendResult:
        settings = get_settings()
        address = sender_address()
        message = EmailMessage()
        message["From"] = formataddr((settings.email_from_name, address))
        message["To"] = to
        message["Subject"] = subject
        message["Date"] = formatdate(localtime=False, usegmt=True)
        message["Message-ID"] = make_msgid(domain=address.rpartition("@")[2] or None)
        message.set_content(text)
        if html is not None:
            message.add_alternative(html, subtype="html")
            html_part = message.get_body(("html",))
            if html_part is not None and f"cid:{LOGO_CID}" in html:
                # Development only (no public logo address): embedded, marked inline with a
                # name, so mail apps show it in the body and not as an attachment.
                html_part.add_related(
                    logo_png(),
                    maintype="image",
                    subtype="png",
                    cid=f"<{LOGO_CID}>",
                    disposition="inline",
                    filename="kulmax-logo.png",
                )
        context = ssl.create_default_context()
        logger.info(
            "SMTP: %s:%s (%s) as %s, from %s",
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_security,
            settings.smtp_username or "(no username)",
            address or "(no sender)",
        )
        try:
            smtp: smtplib.SMTP
            if settings.smtp_security == "ssl":
                smtp = smtplib.SMTP_SSL(
                    settings.smtp_host, settings.smtp_port, timeout=self.timeout, context=context
                )
            else:
                smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=self.timeout)
            with smtp:
                if settings.smtp_security == "starttls":
                    smtp.starttls(context=context)
                smtp.login(settings.smtp_username, settings.smtp_password)
                smtp.send_message(message)
        except smtplib.SMTPAuthenticationError:
            logger.warning("SMTP: login refused for %s", settings.smtp_username)
            return SendResult(False, "The mailbox refused the username or password (SMTP 535)")
        except smtplib.SMTPRecipientsRefused:
            return SendResult(False, f"The mail server refused the address {to}")
        except (smtplib.SMTPException, OSError) as exc:
            logger.warning("Email to %s not sent: %s", to, exc)
            return SendResult(False, f"{type(exc).__name__}: {exc}"[:500])
        return SendResult(True)


@dataclass(frozen=True)
class SentEmail:
    to: str
    subject: str
    text: str
    html: str | None = None


class FakeSender:
    """Keeps every email in `outbox` (tests read them there). `fail_with` makes the
    next sends fail, to test retries."""

    def __init__(self) -> None:
        self.outbox: list[SentEmail] = []
        self.fail_with: str | None = None

    async def send(self, to: str, subject: str, text: str, html: str | None = None) -> SendResult:
        if self.fail_with:
            return SendResult(False, self.fail_with)
        sent = SentEmail(to=to, subject=subject, text=text, html=html)
        self.outbox = [*self.outbox[-199:], sent]
        return SendResult(True)


fake_sender = FakeSender()


def backend_name() -> Literal["smtp", "fake"]:
    return get_settings().email_backend


def get_email_sender() -> EmailSender:
    if backend_name() == "smtp":
        return SmtpSender()
    return fake_sender
