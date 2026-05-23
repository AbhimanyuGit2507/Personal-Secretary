from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, model_validator

from app.models.enums import DeleteScope, JobStatus


class DataExportJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    status: JobStatus
    artifact_path: str | None = None
    expires_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class DataDeletionRequest(BaseModel):
    delete_scope: DeleteScope
    started_at: datetime | None = None
    ended_at: datetime | None = None

    @model_validator(mode="after")
    def validate_date_range(self) -> DataDeletionRequest:
        if self.delete_scope is DeleteScope.DATE_RANGE:
            if self.started_at is None or self.ended_at is None:
                raise ValueError("date_range deletions require started_at and ended_at")
            if self.started_at >= self.ended_at:
                raise ValueError("started_at must be before ended_at")
        elif self.started_at is not None or self.ended_at is not None:
            raise ValueError("started_at and ended_at are only valid for date_range deletions")
        return self


class DataDeletionJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    status: JobStatus
    delete_scope: DeleteScope
    started_at: datetime | None = None
    ended_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
