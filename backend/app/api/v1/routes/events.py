from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.auth import get_api_key_source, get_current_user
from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.models.enums import ActivityCategory, SourceType
from app.models.user import User, UserSource
from app.schemas.events import (
    BehavioralEventRead,
    BrowserEventsRequest,
    IngestionResponse,
    ManualEventRequest,
)
from app.services.ingestion_service import (
    BehavioralEventReadService,
    IngestionRateLimiter,
    IngestionService,
    IngestionValidationError,
    encryptor_from_settings,
)

router = APIRouter(prefix="/events", tags=["events"])


def rate_limiter_from_settings(settings: Settings) -> IngestionRateLimiter:
    return IngestionRateLimiter(
        enabled=settings.ingestion_rate_limit_enabled,
        per_minute=settings.ingestion_rate_limit_per_minute,
    )


@router.post("/browser", response_model=IngestionResponse, status_code=status.HTTP_202_ACCEPTED)
async def ingest_browser_events(
    payload: BrowserEventsRequest,
    source: Annotated[UserSource, Depends(get_api_key_source)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> IngestionResponse:
    limiter = rate_limiter_from_settings(settings)
    await limiter.check(user_id=source.user_id, source_id=source.id)
    service = IngestionService(
        encryptor=encryptor_from_settings(settings),
        max_duration_seconds=settings.ingestion_max_duration_seconds,
    )
    try:
        result = await service.ingest_browser_batch(session, source=source, events=payload.events)
    except IngestionValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await session.commit()
    return IngestionResponse(
        accepted=result.accepted,
        duplicates=result.duplicates,
        events=result.events,
    )


@router.post("/manual", response_model=IngestionResponse, status_code=status.HTTP_202_ACCEPTED)
async def ingest_manual_event(
    payload: ManualEventRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> IngestionResponse:
    limiter = rate_limiter_from_settings(settings)
    await limiter.check(user_id=current_user.id)
    service = IngestionService(
        encryptor=encryptor_from_settings(settings),
        max_duration_seconds=settings.ingestion_max_duration_seconds,
    )
    result = await service.ingest_manual_log(session, user=current_user, event=payload)
    await session.commit()
    return IngestionResponse(
        accepted=result.accepted,
        duplicates=result.duplicates,
        events=result.events,
    )


@router.get("", response_model=list[BehavioralEventRead])
async def list_behavioral_events(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    started_at: Annotated[datetime | None, Query()] = None,
    ended_at: Annotated[datetime | None, Query()] = None,
    category: Annotated[ActivityCategory | None, Query()] = None,
    source_type: Annotated[SourceType | None, Query()] = None,
    domain: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[BehavioralEventRead]:
    service = BehavioralEventReadService(encryptor=encryptor_from_settings(settings))
    return await service.list_events(
        session,
        user=current_user,
        started_at=started_at,
        ended_at=ended_at,
        category=category,
        source_type=source_type,
        domain=domain,
        limit=limit,
        offset=offset,
    )
