from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.enums import GoalStatus, GoalType, Priority


class GoalCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=255)
    goal_type: GoalType = GoalType.LEARNING
    target_date: date | None = None
    priority: Priority = Priority.MEDIUM


class GoalRead(BaseModel):
    id: uuid.UUID
    title: str
    description: str | None = None
    topic: str | None = None
    goal_type: GoalType
    target_date: date | None = None
    status: GoalStatus
    priority: Priority
    created_at: datetime
    updated_at: datetime
