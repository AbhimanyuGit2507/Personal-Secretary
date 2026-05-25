from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import BehavioralEvent


class BehavioralEventWriteRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_raw_event_id(self, raw_event_id: uuid.UUID) -> BehavioralEvent | None:
        return cast(
            BehavioralEvent | None,
            await self.session.scalar(
                select(BehavioralEvent).where(BehavioralEvent.raw_event_id == raw_event_id)
            ),
        )

    async def upsert_for_raw_event(self, event: BehavioralEvent) -> tuple[BehavioralEvent, bool]:
        if event.raw_event_id is not None:
            existing = await self.get_by_raw_event_id(event.raw_event_id)
            if existing is not None:
                return existing, False
        self.session.add(event)
        await self.session.flush()
        return event, True
