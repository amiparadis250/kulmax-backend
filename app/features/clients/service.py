"""Business rules for client accounts; the public interface of the `clients` feature.

Services own the transaction: write operations commit before returning, and events are
published after the commit. See docs/specs/clients.md and ADR 0006.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import events, rate_limit
from app.core.config import get_settings
from app.core.errors import (
    AppError,
    AuthenticationError,
    BusinessRuleError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.pagination import PageParams
from app.core.security import (
    create_token,
    generate_opaque_token,
    hash_opaque_token,
    hash_password,
    new_otp_code,
    otp_hash,
    otp_matches,
    verify_password,
)
from app.core.time import utcnow
from app.features.clients import repository
from app.features.clients.events import (
    PASSWORD_RESET_REQUESTED,
    SIGNUP_EXISTING_EMAIL,
    VERIFICATION_REQUESTED,
    PasswordResetRequested,
    SignupExistingEmail,
    VerificationRequested,
)
from app.features.clients.models import (
    ActionPurpose,
    Client,
    ClientActionToken,
    ClientRefreshToken,
    ClientType,
)
from app.features.clients.schemas import ClientTokenOut, ProfileUpdateIn, SignupIn

VERIFY_EMAIL_TTL = timedelta(hours=48)  # email-change links
VERIFY_CODE_TTL = timedelta(minutes=15)  # signup codes
VERIFY_CODE_ATTEMPTS = (5, VERIFY_CODE_TTL)  # wrong codes per client, then wait or resend
RESET_PASSWORD_TTL = timedelta(hours=1)

# Rate limits (docs/specs/clients.md rule 13): (limit, window)
SIGNUP_PER_IP = (5, timedelta(hours=1))
LOGIN_PER_IP_EMAIL = (10, timedelta(minutes=15))
FORGOT_PER_EMAIL = (3, timedelta(hours=1))
FORGOT_PER_IP = (20, timedelta(hours=1))
RESEND_PER_CLIENT = (3, timedelta(hours=1))

SIGNUP_MESSAGE = "Thanks! We emailed you a 6-digit code to confirm your email address."
FORGOT_MESSAGE = "If an account exists for this email, we have sent a password reset link."


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _invalid_token() -> AppError:
    return AppError("This link is invalid or has expired", code="invalid_token")


# --- lookups (also used by other features) -------------------------------------------------


async def get_client(session: AsyncSession, client_id: uuid.UUID) -> Client:
    client = await repository.get_by_id(session, client_id)
    if client is None:
        raise NotFoundError("Client not found", details={"client_id": str(client_id)})
    return client


async def get_active_client(session: AsyncSession, client_id: uuid.UUID) -> Client | None:
    client = await repository.get_by_id(session, client_id)
    return client if client is not None and client.is_active else None


@dataclass(frozen=True)
class ClientContact:
    """How other features (sales) show a client: company name or full name, and phone."""

    name: str
    phone: str


async def contacts_by_ids(
    session: AsyncSession, ids: set[uuid.UUID]
) -> dict[uuid.UUID, ClientContact]:
    if not ids:
        return {}
    return {
        c.id: ClientContact(name=c.company_name or c.full_name, phone=c.phone)
        for c in await repository.get_by_ids(session, ids)
    }


@dataclass(frozen=True)
class OrderProfile:
    """What `orders` needs to prefill a new order and check the client may order."""

    client_id: uuid.UUID
    client_type: str
    contact_name: str
    company_name: str | None
    phone: str
    email: str
    email_verified: bool
    is_active: bool


async def get_order_profile(session: AsyncSession, client_id: uuid.UUID) -> OrderProfile:
    client = await get_client(session, client_id)
    return OrderProfile(
        client_id=client.id,
        client_type=client.type.value,
        contact_name=client.full_name,
        company_name=client.company_name,
        phone=client.phone,
        email=client.email,
        email_verified=client.email_verified,
        is_active=client.is_active,
    )


# --- tokens --------------------------------------------------------------------------------


def _new_action_token(
    session: AsyncSession,
    client: Client,
    purpose: ActionPurpose,
    ttl: timedelta,
    new_email: str | None = None,
) -> str:
    token, token_hash = generate_opaque_token()
    session.add(
        ClientActionToken(
            client_id=client.id,
            purpose=purpose,
            token_hash=token_hash,
            new_email=new_email,
            expires_at=utcnow() + ttl,
        )
    )
    return token


def _new_verify_code(session: AsyncSession, client: Client) -> str:
    """A 6-digit signup verification code, stored as a keyed hash bound to its row."""
    code = new_otp_code()
    row_id = uuid.uuid4()
    session.add(
        ClientActionToken(
            id=row_id,
            client_id=client.id,
            purpose=ActionPurpose.VERIFY_EMAIL,
            token_hash=otp_hash(str(row_id), code),
            expires_at=utcnow() + VERIFY_CODE_TTL,
        )
    )
    return code


def _new_refresh_token(session: AsyncSession, client_id: uuid.UUID, family_id: uuid.UUID) -> str:
    token, token_hash = generate_opaque_token()
    session.add(
        ClientRefreshToken(
            client_id=client_id,
            family_id=family_id,
            token_hash=token_hash,
            expires_at=utcnow() + timedelta(days=get_settings().client_refresh_token_days),
        )
    )
    return token


def _token_pair(client_id: uuid.UUID, refresh_token: str) -> ClientTokenOut:
    access, expires_in = create_token(client_id, "access", audience="client")
    return ClientTokenOut(access_token=access, refresh_token=refresh_token, expires_in=expires_in)


async def _use_action_token(
    session: AsyncSession, token: str, purpose: ActionPurpose
) -> tuple[ClientActionToken, Client]:
    action = await repository.get_action_token_for_update(
        session, hash_opaque_token(token), purpose
    )
    if action is None or action.used_at is not None or action.expires_at <= utcnow():
        raise _invalid_token()
    client = await repository.get_by_id(session, action.client_id)
    if client is None or not client.is_active:
        raise _invalid_token()
    action.used_at = utcnow()
    return action, client


# --- signup and verification ---------------------------------------------------------------


async def signup(session: AsyncSession, data: SignupIn, *, ip: str) -> str:
    """Create an unverified client and send a verification email. Returns the public message,
    identical whether or not the email already exists (no enumeration)."""
    await rate_limit.hit(
        session, f"client-signup:{ip}", limit=SIGNUP_PER_IP[0], window=SIGNUP_PER_IP[1]
    )
    email = _normalize_email(data.email)

    existing = await repository.get_by_email(session, email)
    if existing is not None:
        await events.publish(
            SIGNUP_EXISTING_EMAIL,
            SignupExistingEmail(
                client_id=existing.id, email=existing.email, full_name=existing.full_name
            ),
        )
        return SIGNUP_MESSAGE

    client = Client(
        type=data.type,
        full_name=data.full_name,
        company_name=data.company_name,
        phone=data.phone,
        email=email,
        password_hash=hash_password(data.password),
        address=data.address,
        business_category=data.business_category,
        tin_number=data.tin_number,
        transport_needed=data.transport_needed,
        is_active=True,
    )
    session.add(client)
    await session.flush()
    code = _new_verify_code(session, client)
    await session.commit()

    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(
            client_id=client.id,
            email=client.email,
            full_name=client.full_name,
            reason="signup",
            code=code,
        ),
    )
    return SIGNUP_MESSAGE


async def verify_email(session: AsyncSession, token: str) -> Client:
    action, client = await _use_action_token(session, token, ActionPurpose.VERIFY_EMAIL)
    if action.new_email is not None:
        other = await repository.get_by_email(session, action.new_email)
        if other is not None and other.id != client.id:
            raise ConflictError("This email is already in use", code="email_taken")
        client.email = action.new_email
    client.email_verified_at = utcnow()
    await session.commit()
    await session.refresh(client)
    return client


async def verify_email_code(session: AsyncSession, client_id: uuid.UUID, code: str) -> Client:
    """The signed-in client types the 6-digit code from the signup email (clients.md rule 3)."""
    client = await get_client(session, client_id)
    if client.email_verified:
        raise ConflictError("Your email is already verified", code="already_verified")
    await rate_limit.hit(
        session,
        f"client-verify-code:{client.id}",
        limit=VERIFY_CODE_ATTEMPTS[0],
        window=VERIFY_CODE_ATTEMPTS[1],
    )
    now = utcnow()
    action = await repository.active_verify_code(session, client.id, now)
    if action is None:
        await session.commit()
        raise BusinessRuleError("This code has expired. Send a new one.", code="code_expired")
    if not otp_matches(action.token_hash, str(action.id), code):
        await session.commit()
        raise BusinessRuleError("That code is not right", code="invalid_code")
    action.used_at = now
    client.email_verified_at = now
    await session.commit()
    await session.refresh(client)
    return client


async def resend_verification(session: AsyncSession, client_id: uuid.UUID) -> None:
    client = await get_client(session, client_id)
    if client.email_verified:
        raise ConflictError("Your email is already verified", code="already_verified")
    await rate_limit.hit(
        session,
        f"client-resend:{client.id}",
        limit=RESEND_PER_CLIENT[0],
        window=RESEND_PER_CLIENT[1],
    )
    now = utcnow()
    await repository.invalidate_unused_action_tokens(
        session, client.id, ActionPurpose.VERIFY_EMAIL, now
    )
    code = _new_verify_code(session, client)
    await session.commit()
    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(
            client_id=client.id,
            email=client.email,
            full_name=client.full_name,
            reason="resend",
            code=code,
        ),
    )


# --- login, refresh, logout ----------------------------------------------------------------


async def login(session: AsyncSession, email: str, password: str, *, ip: str) -> ClientTokenOut:
    email = _normalize_email(email)
    await rate_limit.hit(
        session,
        f"client-login:{ip}:{email}",
        limit=LOGIN_PER_IP_EMAIL[0],
        window=LOGIN_PER_IP_EMAIL[1],
    )
    client = await repository.get_by_email(session, email)
    if not verify_password(password, client.password_hash if client else None) or client is None:
        raise AuthenticationError("Invalid email or password", code="invalid_credentials")
    if not client.is_active:
        raise PermissionDeniedError(
            "Your account has been deactivated. Please contact Kulmax.",
            code="account_deactivated",
        )
    client.last_login_at = utcnow()
    refresh = _new_refresh_token(session, client.id, family_id=uuid.uuid4())
    await session.commit()
    return _token_pair(client.id, refresh)


async def refresh(session: AsyncSession, refresh_token: str) -> ClientTokenOut:
    stored = await repository.get_refresh_token_for_update(
        session, hash_opaque_token(refresh_token)
    )
    now = utcnow()
    if stored is None:
        raise AuthenticationError("Invalid refresh token", code="invalid_token")
    if stored.revoked_at is not None:
        # A revoked token was presented again: assume theft, end the whole login session.
        await repository.revoke_refresh_family(session, stored.family_id, now)
        await session.commit()
        raise AuthenticationError("Invalid refresh token", code="invalid_token")
    if stored.expires_at <= now:
        raise AuthenticationError("Refresh token has expired", code="token_expired")
    client = await get_active_client(session, stored.client_id)
    if client is None:
        raise AuthenticationError("Account not found or inactive", code="invalid_token")

    stored.revoked_at = now
    new_refresh = _new_refresh_token(session, client.id, family_id=stored.family_id)
    await session.commit()
    return _token_pair(client.id, new_refresh)


async def logout(session: AsyncSession, refresh_token: str) -> None:
    stored = await repository.get_refresh_token_for_update(
        session, hash_opaque_token(refresh_token)
    )
    if stored is not None and stored.revoked_at is None:
        stored.revoked_at = utcnow()
    await session.commit()


# --- password reset ------------------------------------------------------------------------


async def forgot_password(session: AsyncSession, email: str, *, ip: str) -> str:
    email = _normalize_email(email)
    await rate_limit.hit(
        session, f"client-forgot-ip:{ip}", limit=FORGOT_PER_IP[0], window=FORGOT_PER_IP[1]
    )
    await rate_limit.hit(
        session,
        f"client-forgot-email:{email}",
        limit=FORGOT_PER_EMAIL[0],
        window=FORGOT_PER_EMAIL[1],
    )
    client = await repository.get_by_email(session, email)
    if client is None or not client.is_active:
        return FORGOT_MESSAGE

    await repository.invalidate_unused_action_tokens(
        session, client.id, ActionPurpose.RESET_PASSWORD, utcnow()
    )
    token = _new_action_token(session, client, ActionPurpose.RESET_PASSWORD, RESET_PASSWORD_TTL)
    await session.commit()
    await events.publish(
        PASSWORD_RESET_REQUESTED,
        PasswordResetRequested(
            client_id=client.id, email=client.email, full_name=client.full_name, token=token
        ),
    )
    return FORGOT_MESSAGE


async def reset_password(session: AsyncSession, token: str, new_password: str) -> None:
    _, client = await _use_action_token(session, token, ActionPurpose.RESET_PASSWORD)
    now = utcnow()
    client.password_hash = hash_password(new_password)
    if client.email_verified_at is None:
        client.email_verified_at = now  # the link proved they own the address
    await repository.revoke_all_refresh_tokens(session, client.id, now)
    await session.commit()


# --- profile -------------------------------------------------------------------------------


async def update_profile(
    session: AsyncSession, client_id: uuid.UUID, data: ProfileUpdateIn
) -> Client:
    client = await get_client(session, client_id)
    changes = data.model_dump(exclude_unset=True)
    changes.pop("current_password", None)

    if "new_password" in changes:
        if not verify_password(data.current_password or "", client.password_hash):
            raise AppError("Current password is incorrect", code="wrong_password")
        client.password_hash = hash_password(changes.pop("new_password"))

    new_type = changes.get("type", client.type)
    if new_type == ClientType.INDIVIDUAL:
        if changes.get("company_name"):
            raise BusinessRuleError(
                "company_name must be empty for an individual account", code="invalid_company_name"
            )
        for name in ("business_category", "tin_number"):
            if changes.get(name):
                raise BusinessRuleError(
                    f"{name} must be empty for an individual account", code="business_only_field"
                )
        changes.update(company_name=None, business_category=None, tin_number=None)
    elif not changes.get("company_name", client.company_name):
        raise BusinessRuleError(
            "company_name is required for a business account", code="invalid_company_name"
        )

    for field_name, value in changes.items():
        setattr(client, field_name, value)
    await session.commit()
    await session.refresh(client)
    return client


async def change_email(
    session: AsyncSession, client_id: uuid.UUID, new_email: str, current_password: str
) -> None:
    """Send a verification link to the new address. The email changes only when it is used."""
    client = await get_client(session, client_id)
    if not verify_password(current_password, client.password_hash):
        raise AppError("Current password is incorrect", code="wrong_password")
    new_email = _normalize_email(new_email)
    if new_email == client.email:
        raise BusinessRuleError("This is already your email", code="same_email")
    if await repository.get_by_email(session, new_email) is not None:
        raise ConflictError("This email is already in use", code="email_taken")

    await repository.invalidate_unused_action_tokens(
        session, client.id, ActionPurpose.VERIFY_EMAIL, utcnow()
    )
    token = _new_action_token(
        session, client, ActionPurpose.VERIFY_EMAIL, VERIFY_EMAIL_TTL, new_email=new_email
    )
    await session.commit()
    await events.publish(
        VERIFICATION_REQUESTED,
        VerificationRequested(
            client_id=client.id,
            email=new_email,
            full_name=client.full_name,
            reason="email_change",
            token=token,
        ),
    )


# --- operations ----------------------------------------------------------------------------


async def list_clients(
    session: AsyncSession,
    params: PageParams,
    *,
    search: str | None = None,
    client_type: ClientType | None = None,
    is_active: bool | None = None,
    email_verified: bool | None = None,
) -> tuple[Sequence[Client], int]:
    return await repository.list_clients(
        session,
        offset=params.offset,
        limit=params.limit,
        search=search,
        client_type=client_type,
        is_active=is_active,
        email_verified=email_verified,
    )


async def set_active(session: AsyncSession, client_id: uuid.UUID, *, active: bool) -> Client:
    client = await get_client(session, client_id)
    if client.is_active == active:
        state = "active" if active else "inactive"
        raise ConflictError(f"Client is already {state}", code=f"already_{state}")
    client.is_active = active
    if not active:
        await repository.revoke_all_refresh_tokens(session, client.id, utcnow())
    await session.commit()
    await session.refresh(client)
    return client


# --- maintenance (worker) ------------------------------------------------------------------


async def cleanup_stale_tokens(session: AsyncSession) -> None:
    now = utcnow()
    await repository.delete_stale_tokens(
        session, action_before=now, refresh_before=now - timedelta(days=7)
    )
    await session.commit()
    await rate_limit.delete_before(session, now - timedelta(days=1))


# --- development seed ------------------------------------------------------------------------


async def seed_demo_client(session: AsyncSession, data: SignupIn) -> Client:
    """Development only (`tasks.py seed-demo`): create a verified, active client, or reset an
    existing one to these details and password. No email is sent."""
    email = _normalize_email(data.email)
    client = await repository.get_by_email(session, email)
    if client is None:
        client = Client(email=email)
        session.add(client)
    client.type = data.type
    client.full_name = data.full_name
    client.company_name = data.company_name
    client.phone = data.phone
    client.address = data.address
    client.business_category = data.business_category
    client.tin_number = data.tin_number
    client.transport_needed = data.transport_needed
    client.password_hash = hash_password(data.password)
    client.is_active = True
    client.email_verified_at = client.email_verified_at or utcnow()
    await session.commit()
    return client
