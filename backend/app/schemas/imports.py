from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import ImportType, JobStatus


class ImportJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    import_type: ImportType
    status: JobStatus
    input_filename: str
    input_sha256: str
    events_created: int
    events_ignored: int
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
