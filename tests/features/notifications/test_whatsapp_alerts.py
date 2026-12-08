"""Staff WhatsApp alerts (notifications.md, Phase 6a). Uses FakeNotifier: no real HTTP."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.core.time import utcnow
from app.features.incidents import service as incidents_service
from app.features.notifications import service
from app.features.notifications.models import Channel, DeliveryStatus, Notification
from app.features.notifications.whatsapp import (
    FakeNotifier,
    OpenWANotifier,
    WhatsAppGatewayError,
    chat_id,
    override_notifier,
)
from app.features.users.models import User
from tests.conftest import MakeUser, auth_headers
from tests.fleet import (
    backdate_dispatch,
    dispatched_order,
    make_api_key,
    make_truck,
    minutes_ago,
    payload,
    reading,
    send,
)

NOTIFY = "/api/v1/ops/notifications"


@pytest.fixture
async def fake() -> AsyncIterator[FakeNotifier]:
    notifier = FakeNotifier()
    override_notifier(notifier)
    yield notifier
    override_notifier(None)


@pytest.fixture
async def team(make_user: MakeUser) -> dict[str, User]:
    """Who should and should not get WhatsApp alerts."""
    return {
        "admin": await make_user(Role.ADMIN, phone="+250788100001"),
        "dispatcher": await make_user(Role.STAFF, phone="0788100002"),
        "no_phone": await make_user(Role.STAFF),
        "accountant": await make_user(Role.ACCOUNTANT, phone="+250788100003"),
        "inactive": await make_user(Role.STAFF, phone="+250788100004", is_active=False),
    }


async def _whatsapp(session: AsyncSession) -> list[Notification]:
    rows = await session.execute(
        select(Notification)
        .where(Notification.channel == Channel.WHATSAPP)
        .order_by(Notification.created_at, Notification.recipient_address)
    )
    return list(rows.scalars().all())


async def _too_warm(
    client: AsyncClient, session: AsyncSession, admin: User, staff: User, plate: str = "RAE451B"
) -> tuple[str, dict[str, Any]]:
    """A truck on a 2-8 °C trip that is too warm for 5 minutes: one `high` incident."""
    truck = await make_truck(client, admin, plate)
    key = await make_api_key(client, admin)
    order = await dispatched_order(client, staff, truck)
    await backdate_dispatch(session, order["id"], 60)
    shown = f"{plate[:3]} {plate[3:6]} {plate[6]}"
    await send(client, key, payload([reading(minutes_ago(m), 9.6) for m in (20, 15)], plate=shown))
    return key, order


def test_chat_ids() -> None:
    assert chat_id("+250788100001") == "250788100001@c.us"
    assert chat_id("0788100002") == "250788100002@c.us"
    assert chat_id("788100002") == "250788100002@c.us"
    assert chat_id("12") is None


async def test_incident_alerts_admins_and_dispatchers_with_a_phone(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    _, order = await _too_warm(client, session, team["admin"], team["dispatcher"])

    rows = await _whatsapp(session)
    assert sorted(r.recipient_address or "" for r in rows) == [
        "250788100001@c.us",
        "250788100002@c.us",
    ]
    text = rows[0].message
    assert "TOO WARM" in text
    assert "RAE 451 B" in text
    assert order["reference"] in text
    assert "9.6 °C (limit 2.0–8.0 °C)" in text  # noqa: RUF001 - a range
    assert "/workspace/incidents" in text
    assert all(r.status == DeliveryStatus.QUEUED for r in rows)

    bell = (await client.get(f"{NOTIFY}/feed", headers=auth_headers(team["admin"]))).json()
    assert [e["template"] for e in bell["items"]] == ["incident_opened"]
    hidden = (await client.get(f"{NOTIFY}/feed", headers=auth_headers(team["accountant"]))).json()
    assert hidden["items"] == []  # the accountant does not see incident alerts


async def test_queue_sends_one_at_a_time_with_a_gap(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    await _too_warm(client, session, team["admin"], team["dispatcher"])
    now = utcnow()
    assert await service.send_next_whatsapp(session, now) is True
    assert await service.send_next_whatsapp(session, now + timedelta(seconds=1)) is False
    assert len(fake.sent) == 1
    assert await service.send_next_whatsapp(session, now + timedelta(seconds=5)) is True
    assert len(fake.sent) == 2
    rows = await _whatsapp(session)
    assert all(r.status == DeliveryStatus.SENT for r in rows)
    assert all(r.attempts == 1 for r in rows)
    # the message id is the idempotency key: a retry can never send twice
    assert {key for _, _, key in fake.sent} == {str(r.id) for r in rows}
    assert await service.send_next_whatsapp(session, now + timedelta(seconds=10)) is False


async def test_failed_send_is_retried_then_marked_failed(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    admin: User,
    staff: User,
    fake: FakeNotifier,
) -> None:
    await make_user(Role.ADMIN, phone="+250788100009")
    await _too_warm(client, session, admin, staff)
    fake.fail = 3
    now = utcnow()
    for minutes in (0, 1, 2):  # retried a minute later each time
        assert await service.send_next_whatsapp(session, now + timedelta(minutes=minutes)) is True
    [row] = await _whatsapp(session)
    assert row.status == DeliveryStatus.FAILED
    assert row.attempts == 3
    assert row.error == "fake failure"
    assert fake.sent == []


async def test_grouped_no_data_is_one_message_per_person(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    for plate in ("RAE451B", "RAD209C"):
        truck = await make_truck(client, team["admin"], plate)
        order = await dispatched_order(client, team["dispatcher"], truck)
        await backdate_dispatch(session, order["id"], 30)
    opened = await incidents_service.check_no_data(session)
    assert len(opened) == 2

    rows = await _whatsapp(session)
    assert len(rows) == 2  # one per recipient, not one per truck
    assert "NO DATA from 2 trucks" in rows[0].message
    assert "RAE 451 B" in rows[0].message
    assert "RAD 209 C" in rows[0].message
    bell = (await client.get(f"{NOTIFY}/feed", headers=auth_headers(team["admin"]))).json()
    assert len(bell["items"]) == 2  # one bell entry per truck


async def test_back_to_normal_message(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    key, _ = await _too_warm(client, session, team["admin"], team["dispatcher"])
    await send(client, key, payload([reading(minutes_ago(10), 5.0)], plate="RAE 451 B"))
    rows = await _whatsapp(session)
    templates = [r.template for r in rows]
    assert templates.count("incident_recovered") == 2
    recovered = next(r for r in rows if r.template == "incident_recovered")
    assert "RAE 451 B" in recovered.message
    assert "back to normal" in recovered.message


async def test_reminders_until_acknowledged_at_most_three(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    await _too_warm(client, session, team["admin"], team["dispatcher"])
    [incident] = await incidents_service.active(session)
    start = incident.opened_at

    assert await service.send_reminders(session, start + timedelta(minutes=10)) == 0
    assert await service.send_reminders(session, start + timedelta(minutes=16)) == 1
    assert await service.send_reminders(session, start + timedelta(minutes=17)) == 0  # not yet
    assert await service.send_reminders(session, start + timedelta(minutes=31)) == 1
    assert await service.send_reminders(session, start + timedelta(minutes=46)) == 1
    assert await service.send_reminders(session, start + timedelta(minutes=61)) == 0  # max 3
    reminders = [r for r in await _whatsapp(session) if r.template == "incident_reminder"]
    assert len(reminders) == 6  # 3 rounds, 2 people each
    assert {r.message.split(":")[0] for r in reminders} == {
        "Reminder 1 of 3",
        "Reminder 2 of 3",
        "Reminder 3 of 3",
    }


async def test_acknowledged_incident_gets_no_reminder(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    await _too_warm(client, session, team["admin"], team["dispatcher"])
    [incident] = await incidents_service.active(session)
    await client.post(
        f"/api/v1/ops/incidents/{incident.id}/acknowledge",
        headers=auth_headers(team["dispatcher"]),
    )
    assert await service.send_reminders(session, incident.opened_at + timedelta(hours=1)) == 0


async def test_whatsapp_off_means_bell_only(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    h = auth_headers(team["admin"])
    r = await client.put(f"{NOTIFY}/settings", json={"whatsapp_enabled": False}, headers=h)
    assert r.json()["whatsapp_enabled"] is False
    await _too_warm(client, session, team["admin"], team["dispatcher"])
    assert await _whatsapp(session) == []
    bell = (await client.get(f"{NOTIFY}/feed", headers=h)).json()
    assert len(bell["items"]) == 1


async def test_disconnection_is_reported_once(
    client: AsyncClient, session: AsyncSession, admin: User, fake: FakeNotifier
) -> None:
    h = auth_headers(admin)
    assert await service.check_whatsapp_session(session) == "ready"
    status = (await client.get(f"{NOTIFY}/whatsapp/status", headers=h)).json()
    assert status["connected"] is True
    assert status["checked_at"]

    fake.status = "disconnected"
    await service.check_whatsapp_session(session)
    await service.check_whatsapp_session(session)  # still down: no second entry
    fake.status = "ready"
    await service.check_whatsapp_session(session)

    bell = (await client.get(f"{NOTIFY}/feed", headers=h)).json()
    # One entry each way. Both rows share the test transaction's timestamp, so order is not fixed.
    assert sorted(e["template"] for e in bell["items"]) == [
        "whatsapp_connected",
        "whatsapp_disconnected",
    ]


async def test_settings_status_and_log_are_admin_only(
    client: AsyncClient,
    session: AsyncSession,
    team: dict[str, User],
    fake: FakeNotifier,
) -> None:
    h = auth_headers(team["admin"])
    assert (await client.get(f"{NOTIFY}/settings", headers=h)).json() == {
        "reminder_interval_minutes": 15,
        "max_whatsapp_reminders": 3,
        "whatsapp_enabled": True,
        "email_enabled": False,
    }
    bad = await client.put(f"{NOTIFY}/settings", json={"reminder_interval_minutes": 1}, headers=h)
    assert bad.status_code == 422

    await _too_warm(client, session, team["admin"], team["dispatcher"])
    await service.send_next_whatsapp(session)
    log = (await client.get(f"{NOTIFY}/log", params={"channel": "whatsapp"}, headers=h)).json()
    assert log["total"] == 2
    assert {x["status"] for x in log["items"]} == {"sent", "queued"}

    for who in ("dispatcher", "accountant"):
        other = auth_headers(team[who])
        for path in ("/settings", "/whatsapp/status", "/log"):
            assert (await client.get(f"{NOTIFY}{path}", headers=other)).status_code == 403


# --- linking the alert number from the staff app --------------------------------------------------


async def test_admin_links_the_alert_number(
    client: AsyncClient, session: AsyncSession, admin: User, fake: FakeNotifier
) -> None:
    h = auth_headers(admin)
    fake.status = "not_created"
    status = (await client.get(f"{NOTIFY}/whatsapp/status", headers=h)).json()
    assert status["connected"] is False
    assert status["status"] == "not_created"
    assert status["backend"] == "fake"
    qr = (await client.get(f"{NOTIFY}/whatsapp/qr", headers=h)).json()
    assert qr == {"qr_code": None, "status": "not_created"}

    started = (await client.post(f"{NOTIFY}/whatsapp/connect", headers=h)).json()
    assert started["status"] == "qr_ready"
    qr = (await client.get(f"{NOTIFY}/whatsapp/qr", headers=h)).json()
    assert qr["qr_code"].startswith("data:image/png;base64,")

    fake.status = "ready"  # the phone scanned it
    linked = (await client.get(f"{NOTIFY}/whatsapp/status", headers=h)).json()
    assert linked["connected"] is True
    assert linked["phone"] == "250700000000"
    assert (await client.get(f"{NOTIFY}/whatsapp/qr", headers=h)).json()["qr_code"] is None

    bell = (await client.get(f"{NOTIFY}/feed", headers=h)).json()
    assert sorted(e["template"] for e in bell["items"]) == [
        "whatsapp_connected",
        "whatsapp_disconnected",
    ]

    gone = (await client.post(f"{NOTIFY}/whatsapp/disconnect", headers=h)).json()
    assert gone["connected"] is False
    assert gone["status"] == "not_created"


async def test_gateway_errors_are_502(
    client: AsyncClient, admin: User, fake: FakeNotifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse() -> None:
        raise WhatsAppGatewayError("OpenWA 401: Invalid API key")

    monkeypatch.setattr(fake, "connect", refuse)
    r = await client.post(f"{NOTIFY}/whatsapp/connect", headers=auth_headers(admin))
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "whatsapp_gateway_error"
    assert "Invalid API key" in r.json()["error"]["message"]


async def test_linking_is_admin_only(
    client: AsyncClient, team: dict[str, User], fake: FakeNotifier
) -> None:
    for who in ("dispatcher", "accountant"):
        h = auth_headers(team[who])
        assert (await client.get(f"{NOTIFY}/whatsapp/qr", headers=h)).status_code == 403
        for path in ("/whatsapp/connect", "/whatsapp/disconnect"):
            assert (await client.post(f"{NOTIFY}{path}", headers=h)).status_code == 403


# --- the real OpenWA client, against a fake OpenWA (httpx.MockTransport) --------------------------

SESSION_ID = "8f3c2b1a-9d4e-4c7a-8b2f-1e6d5a4c3b2a"


class FakeOpenWA:
    """Just enough of OpenWA's session API: routes take the session id, not its name."""

    def __init__(self) -> None:
        self.session: dict[str, Any] | None = None
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        assert request.headers["X-API-Key"] == "secret"
        path, s = request.url.path, self.session
        if request.method == "GET" and path == "/api/sessions":
            match = s is not None and request.url.params["name"] == s["name"]
            return httpx.Response(200, json=[s] if match else [])
        if request.method == "POST" and path == "/api/sessions":
            self.session = {"id": SESSION_ID, "name": "kulmax", "status": "created"}
            self.session |= {"phone": None, "pushName": None, "engineLoaded": False}
            return httpx.Response(201, json=self.session)
        prefix = f"/api/sessions/{SESSION_ID}"
        if s is None or not path.startswith(prefix):
            return httpx.Response(404, json={"message": "Session not found"})
        action = path.removeprefix(prefix)
        if action == "/start":
            s |= {"status": "qr_ready", "engineLoaded": True}
            return httpx.Response(200, json=s)
        if action == "/qr":
            if s["status"] != "qr_ready":
                return httpx.Response(400, json={"message": "QR not ready"})
            return httpx.Response(
                200, json={"qrCode": "data:image/png;base64,QR", "status": "qr_ready"}
            )
        if action == "/messages/send-text":
            assert request.headers["Idempotency-Key"] == "n1"
            return httpx.Response(201, json={"id": "m1"})
        if action == "/logout":
            s |= {"status": "disconnected", "engineLoaded": False, "phone": None}
            return httpx.Response(200, json={"success": True})
        if action == "":
            return httpx.Response(200, json=s)
        return httpx.Response(404, json={"message": "no route"})


async def test_openwa_client_finds_the_session_by_name() -> None:
    openwa = FakeOpenWA()
    notifier = OpenWANotifier(
        "http://openwa:2785", "secret", "kulmax", transport=httpx.MockTransport(openwa)
    )
    assert (await notifier.session_info()).status == "not_created"
    assert (await notifier.send("250788100001@c.us", "hi", "n1")).ok is False

    started = await notifier.connect()
    assert started.status == "qr_ready"
    assert "POST /api/sessions" in openwa.calls
    assert f"POST /api/sessions/{SESSION_ID}/start" in openwa.calls
    assert await notifier.qr_code() == "data:image/png;base64,QR"

    assert openwa.session is not None
    openwa.session |= {"status": "ready", "phone": "250788999000", "pushName": "Kulmax Alerts"}
    info = await notifier.session_info()
    assert (info.status, info.phone, info.name) == ("ready", "250788999000", "Kulmax Alerts")
    assert await notifier.qr_code() is None
    assert (await notifier.connect()).status == "ready"  # linked already: nothing restarted
    assert openwa.calls.count(f"POST /api/sessions/{SESSION_ID}/start") == 1

    assert (await notifier.send("250788100001@c.us", "hi", "n1")).ok is True
    assert f"POST /api/sessions/{SESSION_ID}/messages/send-text" in openwa.calls

    assert (await notifier.disconnect()).status == "disconnected"


async def test_openwa_client_reports_a_bad_key_and_no_gateway() -> None:
    refused = OpenWANotifier(
        "http://openwa:2785",
        "wrong",
        "kulmax",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(401, json={"message": "Invalid API key"})
        ),
    )
    assert (await refused.session_info()).status == "error_401"
    with pytest.raises(WhatsAppGatewayError, match="Invalid API key"):
        await refused.connect()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    offline = OpenWANotifier(
        "http://openwa:2785", "k", "kulmax", transport=httpx.MockTransport(down)
    )
    assert (await offline.session_info()).status == "unreachable"
    assert (await offline.send("250788100001@c.us", "hi", "n1")).error == (
        "OpenWA unreachable: ConnectError"
    )


# --- test message ---------------------------------------------------------------------------


async def test_admin_sends_a_test_message_to_their_own_phone(
    client: AsyncClient, team: dict[str, User], fake: FakeNotifier
) -> None:
    h = auth_headers(team["admin"])
    r = await client.post(f"{NOTIFY}/whatsapp/test", headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "sent"
    assert body["recipient_address"] == "250788100001@c.us"
    assert body["template"] == "whatsapp_test"
    assert fake.sent == [("250788100001@c.us", body["message"], body["id"])]

    other = await client.post(
        f"{NOTIFY}/whatsapp/test", json={"phone": "0788 555 222", "text": "hello"}, headers=h
    )
    assert other.json()["recipient_address"] == "250788555222@c.us"
    assert fake.sent[-1][1] == "hello"

    log = (await client.get(f"{NOTIFY}/log", params={"channel": "whatsapp"}, headers=h)).json()
    assert log["total"] == 2


async def test_failed_test_message_shows_the_reason(
    client: AsyncClient, session: AsyncSession, team: dict[str, User], fake: FakeNotifier
) -> None:
    fake.fail = 1
    r = await client.post(f"{NOTIFY}/whatsapp/test", headers=auth_headers(team["admin"]))
    assert r.status_code == 201
    assert (r.json()["status"], r.json()["error"]) == ("failed", "fake failure")
    # never retried by the worker
    assert await service.send_next_whatsapp(session) is False
    assert len(fake.sent) == 0


async def test_test_message_needs_a_phone_and_is_limited(
    client: AsyncClient, make_user: MakeUser, team: dict[str, User], fake: FakeNotifier
) -> None:
    no_phone = auth_headers(await make_user(Role.ADMIN))
    r = await client.post(f"{NOTIFY}/whatsapp/test", headers=no_phone)
    assert (r.status_code, r.json()["error"]["code"]) == (422, "no_phone")
    r = await client.post(f"{NOTIFY}/whatsapp/test", json={"phone": "12345abcd"}, headers=no_phone)
    assert r.json()["error"]["code"] == "invalid_phone"

    h = auth_headers(team["admin"])
    for _ in range(5):
        assert (await client.post(f"{NOTIFY}/whatsapp/test", headers=h)).status_code == 201
    r = await client.post(f"{NOTIFY}/whatsapp/test", headers=h)
    assert r.status_code == 429
    assert r.headers["Retry-After"]

    for who in ("dispatcher", "accountant"):
        r = await client.post(f"{NOTIFY}/whatsapp/test", headers=auth_headers(team[who]))
        assert r.status_code == 403
