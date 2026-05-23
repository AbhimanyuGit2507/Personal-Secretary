from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.auth import get_current_user
from app.db.session import get_db_session
from app.models.enums import ActivityCategory
from app.models.user import User
from app.repositories.activity_sessions import ActivitySessionRepository
from app.schemas.sessions import ActivitySessionRead

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", response_model=list[ActivitySessionRead])
async def list_activity_sessions(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    started_at: Annotated[datetime | None, Query()] = None,
    ended_at: Annotated[datetime | None, Query()] = None,
    category: Annotated[ActivityCategory | None, Query()] = None,
    topic: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ActivitySessionRead]:
    rows = await ActivitySessionRepository(session).list_for_user(
        user_id=current_user.id,
        started_at=started_at,
        ended_at=ended_at,
        category=category,
        topic=topic,
        limit=limit,
        offset=offset,
    )
    return [
        ActivitySessionRead(
            id=row.id,
            session_type=row.session_type,
            topic=row.topic,
            category=row.category,
            started_at=row.started_at,
            ended_at=row.ended_at,
            duration_seconds=row.duration_seconds,
            confidence=float(row.confidence) if row.confidence is not None else None,
            reconstruction_method=row.reconstruction_method,
            summary=row.summary,
            generation=row.generation,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
