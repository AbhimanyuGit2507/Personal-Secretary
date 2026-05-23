from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import SourceType
from app.models.user import UserSource


class UserSourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_api_key_source(
        self,
        *,
        user_id: uuid.UUID,
        source_type: SourceType,
        external_id: str,
        api_key_hash: str,
        display_name: str | None = None,
    ) -> UserSource:
        source = UserSource(
            user_id=user_id,
            source_type=source_type,
            external_id=external_id,
            display_name=display_name,
            api_key_hash=api_key_hash,
            is_active=True,
        )
        self.session.add(source)
        await self.session.flush()
        return source

    async def get_active_by_api_key_hash(self, api_key_hash: str) -> UserSource | None:
        result = await self.session.execute(
            select(UserSource).where(
                UserSource.api_key_hash == api_key_hash, UserSource.is_active.is_(True)
            )
        )
        return result.scalar_one_or_none()

    async def get_by_user_source_external(
        self, *, user_id: uuid.UUID, source_type: SourceType, external_id: str
    ) -> UserSource | None:
        result = await self.session.execute(
            select(UserSource).where(
                UserSource.user_id == user_id,
                UserSource.source_type == source_type,
                UserSource.external_id == external_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_or_create_source(
        self,
        *,
        user_id: uuid.UUID,
        source_type: SourceType,
        external_id: str,
        display_name: str | None = None,
    ) -> UserSource:
        existing = await self.get_by_user_source_external(
            user_id=user_id, source_type=source_type, external_id=external_id
        )
        if existing is not None:
            return existing
        source = UserSource(
            user_id=user_id,
            source_type=source_type,
            external_id=external_id,
            display_name=display_name,
            is_active=True,
        )
        self.session.add(source)
        await self.session.flush()
        return source
