from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import DeleteScope
from app.models.privacy import DataDeletionJob, DataExportJob


class DataExportJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, *, user_id: uuid.UUID) -> DataExportJob:
        job = DataExportJob(user_id=user_id)
        self.session.add(job)
        await self.session.flush()
        return job

    async def get_for_user(self, *, job_id: uuid.UUID, user_id: uuid.UUID) -> DataExportJob | None:
        result = await self.session.execute(
            select(DataExportJob).where(
                DataExportJob.id == job_id, DataExportJob.user_id == user_id
            )
        )
        return result.scalar_one_or_none()


class DataDeletionJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        delete_scope: DeleteScope,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
    ) -> DataDeletionJob:
        job = DataDeletionJob(
            user_id=user_id,
            delete_scope=delete_scope,
            started_at=started_at,
            ended_at=ended_at,
        )
        self.session.add(job)
        await self.session.flush()
        return job

    async def get_for_user(
        self, *, job_id: uuid.UUID, user_id: uuid.UUID
    ) -> DataDeletionJob | None:
        result = await self.session.execute(
            select(DataDeletionJob).where(
                DataDeletionJob.id == job_id, DataDeletionJob.user_id == user_id
            )
        )
        return result.scalar_one_or_none()
