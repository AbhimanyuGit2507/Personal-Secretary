from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.imports import ImportJob


class ImportJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_for_user(self, *, job_id: uuid.UUID, user_id: uuid.UUID) -> ImportJob | None:
        return cast(
            ImportJob | None,
            await self.session.scalar(
                select(ImportJob).where(ImportJob.id == job_id, ImportJob.user_id == user_id)
            ),
        )

    async def add(self, job: ImportJob) -> ImportJob:
        self.session.add(job)
        await self.session.flush()
        return job
