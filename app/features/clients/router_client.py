"""Client portal: account and profile routes, mounted under `/api/v1/client`."""

from enum import Enum

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentClient, get_current_client, get_verified_client
from app.core.db import get_session
from app.core.errors import ERROR_RESPONSES, RATE_LIMITED_RESPONSES
from app.core.rate_limit import client_ip
from app.features.clients import service
from app.features.clients.schemas import (
    ChangeEmailIn,
    ClientMeOut,
    ClientTokenOut,
    ForgotPasswordIn,
    LoginIn,
    MessageOut,
    ProfileUpdateIn,
    RefreshIn,
    ResetPasswordIn,
    SignupIn,
    TokenIn,
    VerifyCodeIn,
)

router = APIRouter(responses=ERROR_RESPONSES)

AUTH: list[str | Enum] = ["client-auth"]
PROFILE: list[str | Enum] = ["client-profile"]


# --- public routes (no account yet, or authenticated by a token in the body) ----------------


@router.post(
    "/auth/signup",
    response_model=MessageOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=AUTH,
    responses=RATE_LIMITED_RESPONSES,
)
async def signup(
    data: SignupIn, request: Request, session: AsyncSession = Depends(get_session)
) -> MessageOut:
    # Public: creating an account. Rate-limited per IP; never reveals existing emails.
    return MessageOut(message=await service.signup(session, data, ip=client_ip(request)))


@router.post("/auth/verify-email", response_model=ClientMeOut, tags=AUTH)
async def verify_email(data: TokenIn, session: AsyncSession = Depends(get_session)) -> ClientMeOut:
    # Public: authenticated by the single-use token from the email.
    return ClientMeOut.model_validate(await service.verify_email(session, data.token))


@router.post(
    "/auth/login", response_model=ClientTokenOut, tags=AUTH, responses=RATE_LIMITED_RESPONSES
)
async def login(
    data: LoginIn, request: Request, session: AsyncSession = Depends(get_session)
) -> ClientTokenOut:
    # Public: logging in. Rate-limited per IP + email.
    return await service.login(session, data.email, data.password, ip=client_ip(request))


@router.post("/auth/refresh", response_model=ClientTokenOut, tags=AUTH)
async def refresh(data: RefreshIn, session: AsyncSession = Depends(get_session)) -> ClientTokenOut:
    # Public: authenticated by the refresh token in the body.
    return await service.refresh(session, data.refresh_token)


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=AUTH,
)
async def logout(data: RefreshIn, session: AsyncSession = Depends(get_session)) -> Response:
    # Public: revokes the refresh token in the body. Always 204.
    await service.logout(session, data.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/auth/forgot-password",
    response_model=MessageOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=AUTH,
    responses=RATE_LIMITED_RESPONSES,
)
async def forgot_password(
    data: ForgotPasswordIn, request: Request, session: AsyncSession = Depends(get_session)
) -> MessageOut:
    # Public: always the same answer, whether or not the email exists.
    message = await service.forgot_password(session, data.email, ip=client_ip(request))
    return MessageOut(message=message)


@router.post("/auth/reset-password", response_model=MessageOut, tags=AUTH)
async def reset_password(
    data: ResetPasswordIn, session: AsyncSession = Depends(get_session)
) -> MessageOut:
    # Public: authenticated by the single-use token from the email.
    await service.reset_password(session, data.token, data.new_password)
    return MessageOut(message="Your password has been changed. You can now log in.")


# --- authenticated client routes ------------------------------------------------------------


@router.post(
    "/auth/resend-verification",
    response_model=MessageOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=AUTH,
    responses=RATE_LIMITED_RESPONSES,
)
async def resend_verification(
    client: CurrentClient = Depends(get_current_client),
    session: AsyncSession = Depends(get_session),
) -> MessageOut:
    await service.resend_verification(session, client.id)
    return MessageOut(message="We have emailed you a new 6-digit code.")


@router.post(
    "/auth/verify-email-code",
    response_model=ClientMeOut,
    tags=AUTH,
    responses=RATE_LIMITED_RESPONSES,
)
async def verify_email_code(
    data: VerifyCodeIn,
    client: CurrentClient = Depends(get_current_client),
    session: AsyncSession = Depends(get_session),
) -> ClientMeOut:
    """Confirm the email with the 6-digit code sent at signup (or by resend-verification).
    422 `invalid_code` / `code_expired`; 5 tries per 15 minutes, then 429."""
    return ClientMeOut.model_validate(
        await service.verify_email_code(session, client.id, data.code)
    )


@router.get("/me", response_model=ClientMeOut, tags=PROFILE)
async def get_me(
    client: CurrentClient = Depends(get_current_client),
    session: AsyncSession = Depends(get_session),
) -> ClientMeOut:
    return ClientMeOut.model_validate(await service.get_client(session, client.id))


@router.patch("/me", response_model=ClientMeOut, tags=PROFILE)
async def update_me(
    data: ProfileUpdateIn,
    client: CurrentClient = Depends(get_verified_client),
    session: AsyncSession = Depends(get_session),
) -> ClientMeOut:
    return ClientMeOut.model_validate(await service.update_profile(session, client.id, data))


@router.post(
    "/me/change-email",
    response_model=MessageOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=PROFILE,
)
async def change_email(
    data: ChangeEmailIn,
    client: CurrentClient = Depends(get_current_client),
    session: AsyncSession = Depends(get_session),
) -> MessageOut:
    await service.change_email(session, client.id, data.new_email, data.current_password)
    return MessageOut(message="Check your new email address to confirm the change.")
