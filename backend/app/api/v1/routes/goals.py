from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.auth import get_current_user
from app.core.config import Settings, get_settings
from app.core.encryption import AssociatedData
from app.db.session import get_db_session
from app.models.enums import GoalStatus
from app.models.goals import Goal
from app.models.user import User
from app.repositories.goals import GoalRepository
from app.schemas.goals import GoalCreateRequest, GoalRead
from app.services.ingestion_service import encryptor_from_settings

router = APIRouter(prefix="/goals", tags=["goals"])


def _to_read(goal: Goal, description: str | None = None) -> GoalRead:
    return GoalRead(
        id=goal.id,
        title=goal.title,
        description=description,
        topic=goal.topic,
        goal_type=goal.goal_type,
        target_date=goal.target_date,
        status=goal.status,
        priority=goal.priority,
        created_at=goal.created_at,
        updated_at=goal.updated_at,
    )


@router.post("", response_model=GoalRead, status_code=status.HTTP_201_CREATED)
async def create_goal(
    payload: GoalCreateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> GoalRead:
    goal_id = uuid.uuid4()
    description_encrypted = None
    if payload.description:
        description_encrypted = encryptor_from_settings(settings).encrypt(
            payload.description,
            AssociatedData(
                table_name="goals",
                column_name="description_encrypted",
                user_id=str(current_user.id),
                row_id=str(goal_id),
            ),
        )
    goal = Goal(
        id=goal_id,
        user_id=current_user.id,
        source_event_id=None,
        title=payload.title,
        description_encrypted=description_encrypted,
        topic=payload.topic,
        goal_type=payload.goal_type,
        target_date=payload.target_date,
        status=GoalStatus.ACTIVE,
        priority=payload.priority,
        parsed_from_text_encrypted=None,
    )
    await GoalRepository(session).add(goal)
    await session.commit()
    await session.refresh(goal)
    return _to_read(goal, payload.description)


@router.get("", response_model=list[GoalRead])
async def list_goals(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    goal_status: Annotated[GoalStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[GoalRead]:
    rows = await GoalRepository(session).list_for_user(
        user_id=current_user.id,
        status=goal_status,
        limit=limit,
        offset=offset,
    )
    encryptor = encryptor_from_settings(settings)
    result: list[GoalRead] = []
    for row in rows:
        description = None
        if row.description_encrypted is not None:
            description = encryptor.decrypt_text(
                row.description_encrypted,
                AssociatedData(
                    table_name="goals",
                    column_name="description_encrypted",
                    user_id=str(current_user.id),
                    row_id=str(row.id),
                ),
            )
        result.append(_to_read(row, description))
    return result
