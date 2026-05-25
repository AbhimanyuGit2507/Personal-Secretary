from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import ActivityCategory, PrivacyLevel, SourceType
from app.models.events import BehavioralEvent, RawEvent
from app.models.user import UserSource


class RawEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_source_external_event_id(
        self, *, source_id: uuid.UUID, external_event_id: str
    ) -> RawEvent | None:
        return cast(
            RawEvent | None,
            await self.session.scalar(
                select(RawEvent).where(
                    RawEvent.source_id == source_id,
                    RawEvent.external_event_id == external_event_id,
                )
            ),
        )

    async def create_idempotent(
        self,
        *,
        raw_event_id: uuid.UUID,
        user_id: uuid.UUID,
        source_id: uuid.UUID,
        source_type: SourceType,
        external_event_id: str | None,
        event_type: str,
        occurred_at: datetime,
        received_at: datetime,
        payload_encrypted: bytes,
        payload_sha256: str,
        confidence: Decimal,
        privacy_level: PrivacyLevel,
    ) -> tuple[RawEvent, bool]:
        if external_event_id is not None:
            existing = await self.get_by_source_external_event_id(
                source_id=source_id, external_event_id=external_event_id
            )
            if existing is not None:
                return existing, False
        row = RawEvent(
            id=raw_event_id,
            user_id=user_id,
            source_id=source_id,
            source_type=source_type,
            external_event_id=external_event_id,
            event_type=event_type,
            occurred_at=occurred_at,
            received_at=received_at,
            payload_encrypted=payload_encrypted,
            payload_sha256=payload_sha256,
            confidence=confidence,
            privacy_level=privacy_level,
        )
        self.session.add(row)
        await self.session.flush()
        return row, True

    async def add(self, raw_event: RawEvent) -> RawEvent:
        self.session.add(raw_event)
        await self.session.flush()
        return raw_event


class IngestionSourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create_manual_source(self, *, user_id: uuid.UUID) -> UserSource:
        result = await self.session.execute(
            select(UserSource).where(
                UserSource.user_id == user_id,
                UserSource.source_type == SourceType.MANUAL,
                UserSource.external_id == "manual",
            )
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            return existing
        source = UserSource(
            user_id=user_id,
            source_type=SourceType.MANUAL,
            external_id="manual",
            display_name="Manual Logs",
            is_active=True,
        )
        self.session.add(source)
        await self.session.flush()
        return source


class BehavioralEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_user(
        self,
        *,
        user_id: uuid.UUID,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        category: ActivityCategory | None = None,
        source_type: SourceType | None = None,
        domain: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[BehavioralEvent]:
        statement = select(BehavioralEvent).where(BehavioralEvent.user_id == user_id)
        if started_at is not None:
            statement = statement.where(BehavioralEvent.started_at >= started_at)
        if ended_at is not None:
            statement = statement.where(BehavioralEvent.started_at <= ended_at)
        if category is not None:
            statement = statement.where(BehavioralEvent.category == category)
        if domain is not None:
            statement = statement.where(BehavioralEvent.domain == domain)
        if source_type is not None:
            statement = statement.join(RawEvent, BehavioralEvent.raw_event_id == RawEvent.id).where(
                RawEvent.source_type == source_type
            )
        statement = (
            statement.order_by(BehavioralEvent.started_at.desc()).limit(limit).offset(offset)
        )
        return list((await self.session.scalars(statement)).all())

    async def source_types_by_raw_event_ids(
        self, raw_event_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, SourceType]:
        if not raw_event_ids:
            return {}
        result = await self.session.execute(
            select(RawEvent.id, RawEvent.source_type).where(RawEvent.id.in_(raw_event_ids))
        )
        return {row[0]: row[1] for row in result.all()}
