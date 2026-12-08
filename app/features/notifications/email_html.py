# ruff: noqa: E501 - email HTML is kept as readable one-line tags
"""The branded HTML version of every email (notifications.md, "Sending email").

Emails are written as plain text (that is what is logged and what text-only mail apps show).
At send time this turns that text into the Kulmax layout (owner, 2026-12-08): a light grey page,
the logo, a white card with the message, a lime-green footer band with the
company details, and a small logo under it. Paragraphs become paragraphs; links stay links;
the closing "Kulmax" line becomes "Cheers, / Kulmax Team".
Table layout with inline styles: that is what Gmail, Outlook and phone mail apps all render.
The logo is loaded from the staff app's public address (`logo_src`), so nothing is attached.
Without a public https address (development) it is embedded instead (`LOGO_CID`, inline).
"""

import html
import re
from functools import cache
from pathlib import Path

from app.core.config import get_settings

LOGO_CID = "kulmax-logo"
LOGO_FILE = Path(__file__).parent / "assets" / "kulmax-logo.png"

PAGE = "#f4f4f4"  # grey page around the card
CARD = "#ffffff"
TEXT = "#000000"
BAND = "#8dc63f"  # lime-green footer band
BAND_TEXT = "#ffffff"
FONT = "Arial,Helvetica,sans-serif"
FOOTER_FONT = "Calibri,Carlito,'Segoe UI',Arial,sans-serif"

# Footer details (same as the website, web/src/data/company.ts). Confirm them before launch.
COMPANY = {
    "address": "KN 5 Road, Nyarugenge",
    "city": "Kigali-Rwanda",
    "phone": "+250 792 444 435",
}

_SIGN_OFF = "Kulmax"


@cache
def logo_png() -> bytes:
    return LOGO_FILE.read_bytes()


def _linkify(escaped: str) -> str:
    return re.sub(
        r"(https?://[^\s<]+)",
        lambda m: (
            f'<a href="{m.group(1)}" style="color:#1155cc;word-break:break-all">{m.group(1)}</a>'
        ),
        escaped,
    )


def _paragraph(text: str) -> str:
    body = _linkify(html.escape(text)).replace("\n", "<br>")
    return f'<p style="margin:0 0 22px;font-family:{FONT};font-size:16px;line-height:1.5;color:{TEXT}">{body}</p>'


def logo_src() -> str:
    """Where emails load the logo from: EMAIL_LOGO_URL, else the staff app's copy when it is
    public (https), else the embedded image (`cid:`)."""
    settings = get_settings()
    if settings.email_logo_url:
        return settings.email_logo_url
    if settings.staff_app_url.startswith("https://"):
        return f"{settings.staff_app_url.rstrip('/')}/kulmax-logo.png"
    return f"cid:{LOGO_CID}"


def render(template: str, subject: str, text: str) -> str:
    """The HTML email for a logged plain-text email."""
    parts = []
    for block in (b.strip() for b in text.strip().split("\n\n")):
        if not block:
            continue
        if block == _SIGN_OFF:
            parts.append(
                f'<p style="margin:18px 0 0;font-family:{FONT};font-size:16px;line-height:1.5;'
                f'color:{TEXT}">Cheers,<br>Kulmax Team</p>'
            )
        else:
            parts.append(_paragraph(block))
    website = get_settings().client_portal_url.rstrip("/")
    site_label = re.sub(r"^https?://", "", website)
    c = COMPANY
    logo = logo_src()
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(subject)}</title></head>
<body style="margin:0;padding:0;background:#ffffff">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#ffffff">
<tr><td align="center" style="padding:0">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:640px;background:{PAGE}">
<tr><td align="center" style="padding:44px 0 40px">
<img src="{html.escape(logo, quote=True)}" width="300" height="65" alt="KULMAX" style="display:block;border:0;width:300px;max-width:80%;height:auto;font-family:{FONT};font-size:22px;font-weight:700;color:{TEXT}">
</td></tr>
<tr><td style="padding:0 34px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0">
<tr><td style="background:{CARD};padding:40px 36px 28px">
{"".join(parts)}
</td></tr>
<tr><td style="background:{BAND};padding:10px 20px;text-align:center;font-family:{FOOTER_FONT};font-size:14px;line-height:1.9;color:{BAND_TEXT}">
{c["address"]}<br>
<a href="{html.escape(website, quote=True)}" style="color:{BAND_TEXT};text-decoration:underline">{html.escape(site_label)}</a><br>
Tel: {c["phone"]}, {c["city"]}
</td></tr>
</table>
</td></tr>
<tr><td align="center" style="padding:16px 0 36px">
<img src="{html.escape(logo, quote=True)}" width="90" height="20" alt="Kulmax" style="display:block;border:0;width:90px;height:auto">
</td></tr>
</table>
</td></tr>
</table>
</body></html>"""
