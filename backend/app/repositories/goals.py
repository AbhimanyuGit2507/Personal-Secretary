from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goals import Goal


class GoalRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_source_event_id(self, source_event_id: uuid.UUID) -> Goal | None:
        return cast(
            Goal | None,
            await self.session.scalar(select(Goal).where(Goal.source_event_id == source_event_id)),
        )

    async def upsert_for_source_event(self, goal: Goal) -> tuple[Goal, bool]:
        if goal.source_event_id is not None:
            existing = await self.get_by_source_event_id(goal.source_event_id)
            if existing is not None:
                return existing, False
        self.session.add(goal)
        await self.session.flush()
        return goal, True

    async def add(self, goal: Goal) -> Goal:
        self.session.add(goal)
        await self.session.flush()
        return goal

    async def list_for_user(
        self,
        *,
        user_id: uuid.UUID,
        status: object | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Goal]:
        statement = select(Goal).where(Goal.user_id == user_id)
        if status is not None:
            statement = statement.where(Goal.status == status)
        statement = statement.order_by(Goal.target_date.asc().nulls_last(), Goal.created_at.desc())
        statement = statement.limit(limit).offset(offset)
        return list((await self.session.scalars(statement)).all())
