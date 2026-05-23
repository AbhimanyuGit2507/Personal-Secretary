from __future__ import annotations

import uuid
from datetime import datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import RebuildReason, WindowStatus
from app.models.sessions import SessionRebuildWindow


class SessionRebuildWindowRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_existing(
        self,
        *,
        user_id: uuid.UUID,
        affected_start: datetime,
        affected_end: datetime,
        reason: RebuildReason,
    ) -> SessionRebuildWindow | None:
        return cast(
            SessionRebuildWindow | None,
            await self.session.scalar(
                select(SessionRebuildWindow).where(
                    SessionRebuildWindow.user_id == user_id,
                    SessionRebuildWindow.affected_start == affected_start,
                    SessionRebuildWindow.affected_end == affected_end,
                    SessionRebuildWindow.reason == reason,
                )
            ),
        )

    async def create_pending(
        self,
        *,
        user_id: uuid.UUID,
        affected_start: datetime,
        affected_end: datetime,
        reason: RebuildReason,
    ) -> tuple[SessionRebuildWindow, bool]:
        existing = await self.get_existing(
            user_id=user_id,
            affected_start=affected_start,
            affected_end=affected_end,
            reason=reason,
        )
        if existing is not None:
            return existing, False
        row = SessionRebuildWindow(
            user_id=user_id,
            affected_start=affected_start,
            affected_end=affected_end,
            reason=reason,
            status=WindowStatus.PENDING,
            attempt_count=0,
        )
        self.session.add(row)
        await self.session.flush()
        return row, True
