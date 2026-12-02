"""Phone numbers: accept E.164 or a Rwandan local number, store E.164 (`+250788123456`).

Shared plumbing for every feature that stores a phone (clients, orders, users later).
"""

import re
from typing import Annotated

from pydantic import AfterValidator

_E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")


def normalize_phone(value: str) -> str:
    cleaned = re.sub(r"[\s\-().]", "", value)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif re.fullmatch(r"07[0-9]{8}", cleaned):  # local Rwandan mobile, e.g. 0788123456
        cleaned = "+250" + cleaned[1:]
    elif re.fullmatch(r"2507[0-9]{8}", cleaned):
        cleaned = "+" + cleaned
    if not _E164.fullmatch(cleaned):
        raise ValueError("Phone must be in international format, e.g. +250788123456")
    return cleaned


Phone = Annotated[str, AfterValidator(normalize_phone)]
