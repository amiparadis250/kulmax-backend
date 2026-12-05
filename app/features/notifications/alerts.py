"""Staff WhatsApp alert texts (notifications.md, Phase 6a). English, short, with a link.

Kept apart from the service so the wording is easy to review and change in one place.
"""

from collections.abc import Sequence
from datetime import datetime

from app.core.config import get_settings
from app.core.time import business_tz
from app.features.incidents.schemas import IncidentRead

HEADLINE = {
    "high": "TOO WARM",
    "low": "TOO COLD",
    "door_open": "DOOR OPEN TOO LONG",
    "cooling_off": "COOLING OFF",
    "offline": "NO DATA",
}
SUBJECT = {
    "high": "Too warm",
    "low": "Too cold",
    "door_open": "Door open too long",
    "cooling_off": "Cooling off",
    "offline": "No data",
}


def plate(raw: str) -> str:
    """`RAE451B` → `RAE 451 B` (Rwandan plates); anything else unchanged."""
    if len(raw) == 7 and raw[:3].isalpha() and raw[3:6].isdigit() and raw[6].isalpha():
        return f"{raw[:3]} {raw[3:6]} {raw[6]}"
    return raw


def _time(at: datetime) -> str:
    return at.astimezone(business_tz()).strftime("%H:%M")


def _c(value: float | None) -> str:
    return "?" if value is None else f"{value:.1f} °C"


def _link() -> str:
    return f"{get_settings().staff_app_url.rstrip('/')}/workspace/incidents"


def _where(i: IncidentRead) -> str:
    return (
        f"{plate(i.vehicle_plate)} · {i.order_reference}"
        if i.order_reference
        else plate(i.vehicle_plate)
    )


def _detail(i: IncidentRead) -> str:
    since = f"since {_time(i.opened_at)}"
    if i.type in ("high", "low"):
        limits = (
            f" (limit {i.limit_min_c:.1f}–{i.limit_max_c:.1f} °C)"  # noqa: RUF001 - a range
            if i.limit_min_c is not None and i.limit_max_c is not None
            else ""
        )
        return f"{_c(i.peak_temperature_c)}{limits} {since}"
    if i.type == "door_open":
        return f"Cargo door open {since}"
    if i.type == "cooling_off":
        return f"Refrigeration unit off {since}"
    return f"No temperature data {since}"


def alert(i: IncidentRead) -> str:
    return (
        f"Kulmax alert: {HEADLINE[i.type]}\n{_where(i)}\n{_detail(i)}\n"
        f"Acknowledge in the app: {_link()}"
    )


def grouped_no_data(items: Sequence[IncidentRead]) -> str:
    lines = "\n".join(f"- {_where(i)}" for i in items)
    return (
        f"Kulmax alert: NO DATA from {len(items)} trucks\n{lines}\n"
        f"Check the gateways or call the drivers. {_link()}"
    )


def reminder(i: IncidentRead, round_no: int, rounds: int) -> str:
    return (
        f"Reminder {round_no} of {rounds}: {HEADLINE[i.type]} not acknowledged yet\n"
        f"{_where(i)}\n{_detail(i)}\nAcknowledge in the app: {_link()}"
    )


def recovered(i: IncidentRead) -> str:
    back = "data again" if i.type == "offline" else "back to normal"
    at = f" at {_time(i.recovered_at)}" if i.recovered_at else ""
    return (
        f"Kulmax: {_where(i)} {back}{at} ({SUBJECT[i.type].lower()} since {_time(i.opened_at)}).\n"
        f"Still to review and resolve in the app: {_link()}"
    )
