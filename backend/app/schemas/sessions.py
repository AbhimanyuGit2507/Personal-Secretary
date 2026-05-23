from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import ActivityCategory, SessionType


class ActivitySessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_type: SessionType
    topic: str | None = None
    category: ActivityCategory
    started_at: datetime
    ended_at: datetime
    duration_seconds: int
    confidence: float | None = None
    reconstruction_method: str | None = None
    summary: str | None = None
    generation: int
    created_at: datetime
    updated_at: datetime
