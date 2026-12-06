"""WhatsApp senders behind one `Notifier` protocol (ADR 0004). See docs/specs/notifications.md.

`OpenWANotifier` talks to the self-hosted OpenWA gateway; `FakeNotifier` (development, tests)
records messages instead of sending. Another WhatsApp provider = one new class here.

Besides sending, a notifier links the alert number: an admin connects it from the staff app
(`connect` → scan `qr_code` → `ready`) and can unlink it (`disconnect`).
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# OpenWA session statuses (verified against its API docs, 2026-12-05): created, initializing,
# qr_ready, authenticating, ready, disconnected, action_required, failed. Ours: not_created
# (no session with that name yet), unreachable, error_<http status>.
READY = "ready"
QR_READY = "qr_ready"
NOT_CREATED = "not_created"


@dataclass(frozen=True)
class SendResult:
    ok: bool
    error: str | None = None


@dataclass(frozen=True)
class SessionInfo:
    """The alert number's session: `phone` (digits) and `name` (WhatsApp display name) once linked;
    `error` is OpenWA's reason when it failed or is blocked."""

    status: str
    phone: str | None = None
    name: str | None = None
    error: str | None = None


class WhatsAppGatewayError(Exception):
    """OpenWA refused or could not be reached while connecting or disconnecting."""


class Notifier(Protocol):
    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult: ...

    async def session_info(self) -> SessionInfo: ...

    async def connect(self) -> SessionInfo: ...

    async def qr_code(self) -> str | None: ...

    async def disconnect(self) -> SessionInfo: ...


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


def _info(data: dict[str, Any]) -> SessionInfo:
    restriction = data.get("restriction")
    error = data.get("lastError")
    if not error and isinstance(restriction, dict):
        error = f"Blocked by WhatsApp: {restriction.get('kind')} ({restriction.get('code')})"
    return SessionInfo(
        status=str(data.get("status") or "unknown"),
        phone=data.get("phone") or None,
        name=data.get("pushName") or None,
        error=str(error)[:300] if error else None,
    )


def _reason(r: httpx.Response) -> str:
    try:
        message = r.json().get("message")
    except ValueError:
        message = None
    if isinstance(message, list):
        message = "; ".join(str(m) for m in message)
    return f"OpenWA {r.status_code}: {str(message or r.text)[:300]}"


class OpenWANotifier:
    """OpenWA's session routes take the session **id** (a UUID it assigns), not its name, so the
    configured name (`OPENWA_SESSION`) is looked up with `GET /api/sessions?name=`."""

    # Starting whatsapp-web.js launches a browser: it can take a while.
    START_TIMEOUT = 90.0

    def __init__(
        self,
        base_url: str,
        api_key: str,
        session: str,
        timeout: float = 15,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base = base_url.rstrip("/") + "/api"
        self.headers = {"X-API-Key": api_key}
        self.session = session
        self.timeout = timeout
        self.transport = transport

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base,
            headers=self.headers,
            timeout=timeout or self.timeout,
            transport=self.transport,
        )

    async def _find(self, http: httpx.AsyncClient) -> dict[str, Any] | None:
        """The session named `self.session`, or None. Raises on any other answer."""
        r = await http.get("/sessions", params={"name": self.session})
        if r.status_code != 200:
            raise WhatsAppGatewayError(_reason(r))
        found = [s for s in r.json() if s.get("name") == self.session]
        return found[0] if found else None

    async def _session_id(self, http: httpx.AsyncClient) -> str | None:
        found = await self._find(http)
        return str(found["id"]) if found else None

    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult:
        try:
            async with self._client() as http:
                session_id = await self._session_id(http)
                if session_id is None:
                    return SendResult(ok=False, error="WhatsApp is not connected (no session)")
                r = await http.post(
                    f"/sessions/{session_id}/messages/send-text",
                    json={"chatId": chat_id, "text": text},
                    headers={"Idempotency-Key": idempotency_key},
                )
        except httpx.HTTPError as exc:
            return SendResult(ok=False, error=f"OpenWA unreachable: {exc.__class__.__name__}")
        except WhatsAppGatewayError as exc:
            return SendResult(ok=False, error=str(exc))
        if r.status_code in (200, 201):
            return SendResult(ok=True)
        return SendResult(ok=False, error=_reason(r))

    async def session_info(self) -> SessionInfo:
        try:
            async with self._client() as http:
                found = await self._find(http)
        except httpx.HTTPError:
            return SessionInfo(status="unreachable")
        except WhatsAppGatewayError as exc:
            code = str(exc).split(":")[0].removeprefix("OpenWA ")
            return SessionInfo(status=f"error_{code}", error=str(exc))
        return _info(found) if found else SessionInfo(status=NOT_CREATED)

    async def connect(self) -> SessionInfo:
        """Create the session if it does not exist yet, then start it (a QR code follows)."""
        try:
            async with self._client(self.START_TIMEOUT) as http:
                found = await self._find(http)
                if found is None:
                    r = await http.post("/sessions", json={"name": self.session})
                    if r.status_code not in (200, 201):
                        raise WhatsAppGatewayError(_reason(r))
                    found = r.json()
                if found.get("status") == READY or found.get("engineLoaded"):
                    return _info(found)  # linked already, or starting / waiting for the scan
                r = await http.post(f"/sessions/{found['id']}/start")
                # 400 = already started or starting: fine, the QR code will come.
                if r.status_code not in (200, 201, 400):
                    raise WhatsAppGatewayError(_reason(r))
                if r.status_code == 400:
                    return await self._refetch(http, str(found["id"]))
                return _info(r.json())
        except httpx.HTTPError as exc:
            raise WhatsAppGatewayError(f"OpenWA unreachable: {exc.__class__.__name__}") from exc

    async def qr_code(self) -> str | None:
        """The QR code to scan (a PNG data URL), or None while there is none to show."""
        try:
            async with self._client() as http:
                session_id = await self._session_id(http)
                if session_id is None:
                    return None
                r = await http.get(f"/sessions/{session_id}/qr")
        except httpx.HTTPError as exc:
            raise WhatsAppGatewayError(f"OpenWA unreachable: {exc.__class__.__name__}") from exc
        if r.status_code == 200:
            qr = r.json().get("qrCode")
            return str(qr) if qr else None
        if r.status_code == 400:  # not started, not ready yet, or linked already
            return None
        raise WhatsAppGatewayError(_reason(r))

    async def disconnect(self) -> SessionInfo:
        """Unlink the phone (it disappears from "Linked devices") so another number can be linked.
        A session that is not running cannot be unlinked; it is deleted instead (its stored login
        goes with it)."""
        try:
            async with self._client(self.START_TIMEOUT) as http:
                found = await self._find(http)
                if found is None:
                    return SessionInfo(status=NOT_CREATED)
                session_id = str(found["id"])
                if found.get("engineLoaded"):
                    r = await http.post(f"/sessions/{session_id}/logout")
                    if r.status_code in (200, 201):
                        return await self._refetch(http, session_id)
                    logger.warning("OpenWA logout refused, deleting the session: %s", _reason(r))
                r = await http.delete(f"/sessions/{session_id}")
                if r.status_code not in (200, 202, 204, 404):
                    raise WhatsAppGatewayError(_reason(r))
                return SessionInfo(status=NOT_CREATED)
        except httpx.HTTPError as exc:
            raise WhatsAppGatewayError(f"OpenWA unreachable: {exc.__class__.__name__}") from exc

    async def _refetch(self, http: httpx.AsyncClient, session_id: str) -> SessionInfo:
        r = await http.get(f"/sessions/{session_id}")
        if r.status_code != 200:
            raise WhatsAppGatewayError(_reason(r))
        return _info(r.json())


# A 1x1 PNG: what the fake shows as its QR code.
FAKE_QR = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@dataclass
class FakeNotifier:
    """Records messages; `fail` makes the next sends fail (tests). Linking: `connect` → `qr_ready`;
    with `auto_scan` (development) the QR code counts as scanned once it has been shown."""

    sent: list[tuple[str, str, str]] = field(default_factory=list)
    status: str = READY
    phone: str = "250700000000"
    fail: int = 0
    auto_scan: bool = False
    _qr_shown: bool = False

    async def send(self, chat_id: str, text: str, idempotency_key: str) -> SendResult:
        if self.fail > 0:
            self.fail -= 1
            return SendResult(ok=False, error="fake failure")
        self.sent.append((chat_id, text, idempotency_key))
        logger.info("WhatsApp (fake) to %s:\n%s", chat_id, text)
        return SendResult(ok=True)

    async def session_info(self) -> SessionInfo:
        if self.auto_scan and self._qr_shown and self.status == QR_READY:
            self.status, self._qr_shown = READY, False
        if self.status == READY:
            return SessionInfo(status=READY, phone=self.phone, name="Kulmax (test mode)")
        return SessionInfo(status=self.status)

    async def connect(self) -> SessionInfo:
        if self.status != READY:
            self.status = QR_READY
        return await self.session_info()

    async def qr_code(self) -> str | None:
        if self.status != QR_READY:
            return None
        self._qr_shown = True
        return FAKE_QR

    async def disconnect(self) -> SessionInfo:
        self.status = NOT_CREATED
        return await self.session_info()


_fake = FakeNotifier(auto_scan=True)
_override: Notifier | None = None


def backend_name() -> Literal["openwa", "fake"]:
    """`openwa` or `fake` (development: nothing is really sent)."""
    return "fake" if isinstance(get_notifier(), FakeNotifier) else "openwa"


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
