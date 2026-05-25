from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import ActivityCategory
from app.models.events import BehavioralEvent
from app.models.sessions import ActivitySession, ActivitySessionEvent


class ActivitySessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def acquire_rebuild_lock(self, *, user_id: uuid.UUID, local_day: str) -> None:
        """Acquire a transaction-scoped per-user/day PostgreSQL advisory lock.

        Unit tests can replace this repository with a fake that records calls. In
        production this serializes overlapping rebuild workers for the same user
        timeline while allowing unrelated users/days to rebuild concurrently.
        """
        key = advisory_lock_key(user_id=user_id, local_day=local_day)
        await self.session.execute(select(func.pg_advisory_xact_lock(key)))

    async def load_events_for_window(
        self,
        *,
        user_id: uuid.UUID,
        started_before: datetime,
        ended_after: datetime,
    ) -> list[BehavioralEvent]:
        statement = (
            select(BehavioralEvent)
            .where(
                BehavioralEvent.user_id == user_id,
                BehavioralEvent.started_at < started_before,
                effective_event_end_expression() > ended_after,
            )
            .order_by(BehavioralEvent.started_at.asc(), BehavioralEvent.id.asc())
        )
        return list((await self.session.scalars(statement)).all())

    async def delete_overlapping_sessions(
        self,
        *,
        user_id: uuid.UUID,
        started_before: datetime,
        ended_after: datetime,
    ) -> int:
        session_ids = list(
            (
                await self.session.scalars(
                    select(ActivitySession.id).where(
                        ActivitySession.user_id == user_id,
                        ActivitySession.started_at < started_before,
                        ActivitySession.ended_at > ended_after,
                    )
                )
            ).all()
        )
        if not session_ids:
            return 0
        await self.session.execute(
            delete(ActivitySessionEvent).where(ActivitySessionEvent.session_id.in_(session_ids))
        )
        await self.session.execute(
            delete(ActivitySession).where(ActivitySession.id.in_(session_ids))
        )
        return len(session_ids)

    async def create_session_with_events(
        self,
        session_row: ActivitySession,
        event_ids: list[uuid.UUID],
    ) -> ActivitySession:
        self.session.add(session_row)
        await self.session.flush()
        for position, event_id in enumerate(event_ids):
            self.session.add(
                ActivitySessionEvent(
                    session_id=session_row.id,
                    behavioral_event_id=event_id,
                    position=position,
                )
            )
        await self.session.flush()
        return session_row

    async def list_for_user(
        self,
        *,
        user_id: uuid.UUID,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        category: ActivityCategory | None = None,
        topic: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ActivitySession]:
        statement = select(ActivitySession).where(ActivitySession.user_id == user_id)
        if started_at is not None:
            statement = statement.where(ActivitySession.ended_at > started_at)
        if ended_at is not None:
            statement = statement.where(ActivitySession.started_at < ended_at)
        if category is not None:
            statement = statement.where(ActivitySession.category == category)
        if topic is not None:
            statement = statement.where(ActivitySession.topic == topic)
        statement = (
            statement.order_by(ActivitySession.started_at.asc(), ActivitySession.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.scalars(statement)).all())


def advisory_lock_key(*, user_id: uuid.UUID, local_day: str) -> int:
    digest = hashlib.blake2b(f"{user_id}:{local_day}".encode(), digest_size=8).digest()
    # PostgreSQL bigint is signed int64. Keep the high bit clear for portability.
    return int.from_bytes(digest, byteorder="big", signed=False) & ((1 << 63) - 1)


def effective_event_end_expression() -> ColumnElement[datetime]:
    return func.coalesce(
        BehavioralEvent.ended_at,
        BehavioralEvent.started_at
        + func.make_interval(0, 0, 0, 0, 0, 0, BehavioralEvent.duration_seconds),
        BehavioralEvent.started_at,
    )
