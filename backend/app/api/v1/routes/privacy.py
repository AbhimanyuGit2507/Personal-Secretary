from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.auth import get_current_user
from app.db.session import get_db_session
from app.models.user import User
from app.repositories.privacy_jobs import DataDeletionJobRepository, DataExportJobRepository
from app.schemas.privacy import DataDeletionJobRead, DataDeletionRequest, DataExportJobRead
from app.services.queue_outbox_service import QueueOutboxService

router = APIRouter(prefix="/privacy", tags=["privacy"])


@router.post("/export", response_model=DataExportJobRead, status_code=status.HTTP_202_ACCEPTED)
async def create_export_job(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DataExportJobRead:
    job = await DataExportJobRepository(session).create(user_id=current_user.id)
    await QueueOutboxService().enqueue_maintenance(session, job_type="data_export", job_id=job.id)
    await session.commit()
    return DataExportJobRead.model_validate(job)


@router.get("/export/{job_id}", response_model=DataExportJobRead)
async def get_export_job(
    job_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DataExportJobRead:
    job = await DataExportJobRepository(session).get_for_user(
        job_id=job_id, user_id=current_user.id
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="export job not found")
    return DataExportJobRead.model_validate(job)


@router.post("/delete", response_model=DataDeletionJobRead, status_code=status.HTTP_202_ACCEPTED)
async def create_deletion_job(
    payload: DataDeletionRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DataDeletionJobRead:
    job = await DataDeletionJobRepository(session).create(
        user_id=current_user.id,
        delete_scope=payload.delete_scope,
        started_at=payload.started_at,
        ended_at=payload.ended_at,
    )
    await QueueOutboxService().enqueue_maintenance(session, job_type="data_deletion", job_id=job.id)
    await session.commit()
    return DataDeletionJobRead.model_validate(job)
