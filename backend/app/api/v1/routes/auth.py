from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import (
    TokenValidationError,
    create_access_token,
    generate_api_key,
    generate_refresh_token,
    hash_api_key,
    hash_password,
    hash_refresh_token,
    utc_now,
    validate_access_token,
    verify_password,
)
from app.db.session import get_db_session
from app.models.user import RefreshToken, User, UserSource
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.user_sources import UserSourceRepository
from app.repositories.users import UserRepository
from app.schemas.auth import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    AuthResponse,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)

router = APIRouter(prefix="/auth", tags=["auth"])
bearer_scheme = HTTPBearer(auto_error=False)


def _token_pair(*, user_id: uuid.UUID, settings: Settings) -> tuple[str, str]:
    access_token = create_access_token(
        subject=str(user_id),
        secret_key=settings.jwt_secret,
        expires_delta=timedelta(minutes=settings.access_token_minutes),
    )
    refresh_token = generate_refresh_token()
    return access_token, refresh_token


async def _create_token_pair_for_user(
    session: AsyncSession,
    request: Request,
    user: User,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> tuple[str, str, RefreshToken]:
    issued_at = now or utc_now()
    access_token, refresh_token = _token_pair(user_id=user.id, settings=settings)
    refresh_record = await RefreshTokenRepository(session).create(
        user_id=user.id,
        token_hash=hash_refresh_token(refresh_token),
        expires_at=issued_at + timedelta(days=settings.refresh_token_days),
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
    )
    return access_token, refresh_token, refresh_record


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="missing bearer token")
    try:
        claims = validate_access_token(credentials.credentials, secret_key=settings.jwt_secret)
        user_id = uuid.UUID(claims.subject)
    except (TokenValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid access token"
        ) from exc
    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid access token")
    return user


async def get_api_key_source(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> UserSource:
    if not x_api_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="missing API key")
    source = await UserSourceRepository(session).get_active_by_api_key_hash(hash_api_key(x_api_key))
    if source is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid API key")
    return source


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthResponse:
    users = UserRepository(session)
    existing_user_count = await users.count_users()
    if existing_user_count > 0 and not settings.allow_admin_bootstrap_registration:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="registration is closed after the first user is created",
        )
    if await users.get_by_email(payload.email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="email already registered")

    user = await users.create(
        email=payload.email,
        password_hash=hash_password(payload.password),
        timezone=payload.timezone,
        display_name=payload.display_name,
        phone_e164=payload.phone_e164,
    )
    access_token, refresh_token, _ = await _create_token_pair_for_user(
        session, request, user, settings
    )
    await session.commit()
    return AuthResponse(user=user, access_token=access_token, refresh_token=refresh_token)


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthResponse:
    user = await UserRepository(session).get_by_email(payload.email)
    if (
        user is None
        or not user.is_active
        or not verify_password(payload.password, user.password_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid email or password"
        )

    access_token, refresh_token, _ = await _create_token_pair_for_user(
        session, request, user, settings
    )
    await session.commit()
    return AuthResponse(user=user, access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=TokenPair)
async def refresh(
    payload: RefreshRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenPair:
    refresh_repo = RefreshTokenRepository(session)
    stored_token = await refresh_repo.get_by_hash(hash_refresh_token(payload.refresh_token))
    now = utc_now()
    if (
        stored_token is None
        or stored_token.revoked_at is not None
        or stored_token.expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token"
        )

    user = await UserRepository(session).get_by_id(stored_token.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token"
        )

    access_token, new_refresh_token, replacement = await _create_token_pair_for_user(
        session, request, user, settings, now=now
    )
    await refresh_repo.revoke(stored_token, revoked_at=now, replaced_by_token_id=replacement.id)
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=new_refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    payload: LogoutRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> None:
    refresh_repo = RefreshTokenRepository(session)
    stored_token = await refresh_repo.get_by_hash(hash_refresh_token(payload.refresh_token))
    if stored_token is not None and stored_token.revoked_at is None:
        await refresh_repo.revoke(stored_token, revoked_at=utc_now())
        await session.commit()


@router.post("/api-keys", response_model=ApiKeyCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiKeyCreateResponse:
    api_key = generate_api_key()
    source = await UserSourceRepository(session).create_api_key_source(
        user_id=current_user.id,
        source_type=payload.source_type,
        external_id=payload.external_id,
        display_name=payload.display_name,
        api_key_hash=hash_api_key(api_key),
    )
    await session.commit()
    return ApiKeyCreateResponse(
        id=source.id,
        source_type=source.source_type,
        external_id=source.external_id,
        api_key=api_key,
        created_at=source.created_at,
    )
