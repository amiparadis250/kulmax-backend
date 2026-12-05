"""WhatsApp senders behind one `Notifier` protocol (ADR 0004). See docs/specs/notifications.md.

`OpenWANotifier` talks to the self-hosted OpenWA gateway; `FakeNotifier` (development, tests)
records messages instead of sending. Another WhatsApp provider = one new class here.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# OpenWA session statuses (verified against its API docs, 2026-12-05).
READY = "ready"


@dataclass(frozen=True)
class SendResult:
    ok: bool
    error: str | None = None


class Notifier(Protocol):
    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult: ...

    async def session_status(self) -> str: ...


def chat_id(phone: str) -> str | None:
    """A staff phone as a WhatsApp chat id: digits only, Rwandan local numbers made
    international (07… / 7… → 2507…), then `@c.us`. None when it cannot be a phone."""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10 and digits.startswith("07"):
        digits = "250" + digits[1:]
    elif len(digits) == 9 and digits.startswith("7"):
        digits = "250" + digits
    if not 9 <= len(digits) <= 15:
        return None
    return f"{digits}@c.us"


class OpenWANotifier:
    def __init__(self, base_url: str, api_key: str, session: str, timeout: float = 15) -> None:
        self.base = base_url.rstrip("/") + "/api"
        self.headers = {"X-API-Key": api_key}
        self.session = session
        self.timeout = timeout

    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult:
        url = f"{self.base}/sessions/{self.session}/messages/send-text"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                r = await http.post(
                    url,
                    json={"chatId": chat_id, "text": text},
                    headers={**self.headers, "Idempotency-Key": idempotency_key},
                )
        except httpx.HTTPError as exc:
            return SendResult(ok=False, error=f"OpenWA unreachable: {exc.__class__.__name__}")
        if r.status_code in (200, 201):
            return SendResult(ok=True)
        return SendResult(ok=False, error=f"OpenWA {r.status_code}: {r.text[:300]}")

    async def session_status(self) -> str:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                r = await http.get(f"{self.base}/sessions/{self.session}", headers=self.headers)
        except httpx.HTTPError:
            return "unreachable"
        if r.status_code != 200:
            return f"error_{r.status_code}"
        status = r.json().get("status")
        return str(status) if status else "unknown"


@dataclass
class FakeNotifier:
    """Records messages; `fail` makes the next sends fail (tests)."""

    sent: list[tuple[str, str, str]] = field(default_factory=list)
    status: str = READY
    fail: int = 0

    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult:
        if self.fail > 0:
            self.fail -= 1
            return SendResult(ok=False, error="fake failure")
        self.sent.append((chat_id, text, idempotency_key))
        logger.info("WhatsApp (fake) to %s:\n%s", chat_id, text)
        return SendResult(ok=True)

    async def session_status(self) -> str:
        return self.status


_fake = FakeNotifier()
_override: Notifier | None = None


def get_notifier() -> Notifier:
    if _override is not None:
        return _override
    settings = get_settings()
    if settings.whatsapp_backend == "openwa":
        return OpenWANotifier(settings.openwa_url, settings.openwa_api_key, settings.openwa_session)
    return _fake


def override_notifier(notifier: Notifier | None) -> None:
    """Tests: send through this notifier (None restores the configured one)."""
    global _override
    _override = notifier
