"""Events published by `clients` (consumed by `notifications`, which sends the emails).

Raw tokens travel only in-process so the email link can be built; never log these payloads.
"""

import uuid
from dataclasses import dataclass, field
from typing import Literal

VERIFICATION_REQUESTED = "client.verification_requested"
PASSWORD_RESET_REQUESTED = "client.password_reset_requested"  # noqa: S105 - event name
SIGNUP_EXISTING_EMAIL = "client.signup_existing_email"


@dataclass(frozen=True)
class VerificationRequested:
    client_id: uuid.UUID
    email: str  # where to send it (the NEW address for an email change)
    full_name: str
    reason: Literal["signup", "email_change", "resend"]
    # Signup / resend: a 6-digit `code` to type in the portal. Email change: a link `token`.
    token: str | None = field(default=None, repr=False)
    code: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PasswordResetRequested:
    client_id: uuid.UUID
    email: str
    full_name: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class SignupExistingEmail:
    client_id: uuid.UUID
    email: str
    full_name: str
