"""Events published by `inquiries` (consumed by `notifications` in Phase 6)."""

import uuid
from dataclasses import dataclass

INQUIRY_RECEIVED = "inquiry.received"


@dataclass(frozen=True)
class InquiryReceived:
    inquiry_id: uuid.UUID
    name: str
    email: str
