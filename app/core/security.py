"""Password hashing (argon2), JWT encoding/decoding and opaque tokens. No database access here.

JWTs always carry an audience (`aud`): `staff` or `client` (ADR 0006). Decoding requires the
expected audience, so a token for one audience never works on the other's routes.
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import get_settings
from app.core.errors import AuthenticationError
from app.core.time import utcnow

TokenType = Literal["access", "refresh"]
Audience = Literal["staff", "client"]

_password_hash = PasswordHash((Argon2Hasher(),))

# Used to spend the same time verifying when the account does not exist (no enumeration).
_DUMMY_HASH = _password_hash.hash("kulmax-dummy-password")


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None:
        _password_hash.verify(password, _DUMMY_HASH)
        return False
    return _password_hash.verify(password, password_hash)


@dataclass(frozen=True)
class TokenPayload:
    subject_id: uuid.UUID
    token_type: TokenType
    audience: Audience


def _lifetime(token_type: TokenType, audience: Audience) -> timedelta:
    settings = get_settings()
    if audience == "client":
        if token_type != "access":  # noqa: S105 - token kind, not a secret
            # Client refresh tokens are opaque and stored hashed (see clients feature).
            raise ValueError("Client refresh tokens are opaque, not JWTs")
        return timedelta(minutes=settings.client_access_token_minutes)
    if token_type == "access":  # noqa: S105 - token kind, not a secret
        return timedelta(minutes=settings.access_token_minutes)
    return timedelta(days=settings.refresh_token_days)


def create_token(
    subject_id: uuid.UUID, token_type: TokenType, *, audience: Audience
) -> tuple[str, int]:
    """Return (token, lifetime_in_seconds)."""
    settings = get_settings()
    lifetime = _lifetime(token_type, audience)
    now = utcnow()
    claims = {
        "sub": str(subject_id),
        "aud": audience,
        "type": token_type,
        "iat": now,
        "exp": now + lifetime,
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, int(lifetime.total_seconds())


def decode_token(token: str, expected_type: TokenType, *, audience: Audience) -> TokenPayload:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=audience,
            options={"require": ["sub", "aud", "type", "exp"]},
        )
        subject_id = uuid.UUID(claims["sub"])
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token has expired", code="token_expired") from exc
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthenticationError("Invalid token", code="invalid_token") from exc
    if claims["type"] != expected_type:
        raise AuthenticationError("Wrong token type", code="invalid_token")
    return TokenPayload(subject_id=subject_id, token_type=expected_type, audience=audience)


def generate_opaque_token() -> tuple[str, str]:
    """Random URL-safe token for refresh / verification / reset / device use.

    Returns (token, sha256_hex). Store only the hash; show the token once.
    """
    token = secrets.token_urlsafe(32)
    return token, hash_opaque_token(token)


def hash_opaque_token(token: str) -> str:
    # High-entropy random tokens: a fast hash is safe and allows an indexed lookup.
    return hashlib.sha256(token.encode()).hexdigest()


# --- short one-time codes (client email verification, clients.md rule 3) ---------------------


def new_otp_code(digits: int = 6) -> str:
    return f"{secrets.randbelow(10**digits):0{digits}d}"


def otp_hash(scope: str, code: str) -> str:
    """Keyed hash of a short code, bound to `scope` (the stored row's id). A 6-digit code has too
    few values for a plain hash: without JWT_SECRET the stored hash is useless."""
    key = get_settings().jwt_secret.encode()
    return hmac.new(key, f"{scope}:{code.strip()}".encode(), hashlib.sha256).hexdigest()


def otp_matches(stored_hash: str, scope: str, code: str) -> bool:
    return hmac.compare_digest(stored_hash, otp_hash(scope, code))
