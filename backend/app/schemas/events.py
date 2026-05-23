from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import ActivityCategory, ClassificationMethod, EventKind, SourceType


class BrowserEventInput(BaseModel):
    external_event_id: str = Field(min_length=1, max_length=255)
    url: str = Field(min_length=1, max_length=4096)
    title: str | None = Field(default=None, max_length=1024)
    started_at: datetime = Field(validation_alias=AliasChoices("started_at", "occurred_at"))
    ended_at: datetime | None = None
    duration_seconds: int | None = Field(default=None, le=172800)
    idle: bool = False
    window_focused: bool = True
    metadata: dict[str, object] = Field(default_factory=dict)

    @field_validator("external_event_id")
    @classmethod
    def normalize_external_event_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("external_event_id must not be blank")
        return normalized

    @field_validator("url")
    @classmethod
    def normalize_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("url must not be blank")
        return normalized


class BrowserEventsRequest(BaseModel):
    events: list[BrowserEventInput] = Field(min_length=1, max_length=100)


class ManualEventRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    external_event_id: str | None = Field(default=None, max_length=255)
    occurred_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: int | None = Field(default=None, le=172800)
    metadata: dict[str, object] = Field(default_factory=dict)

    @field_validator("text")
    @classmethod
    def validate_english_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("text must not be blank")
        try:
            normalized.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("manual logs currently accept English/ASCII text only") from exc
        return normalized

    @field_validator("external_event_id")
    @classmethod
    def normalize_optional_external_event_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_temporal_order(self) -> ManualEventRequest:
        if (
            self.started_at is not None
            and self.ended_at is not None
            and self.ended_at < self.started_at
        ):
            raise ValueError("ended_at must be after started_at")
        return self


class IngestedEventRead(BaseModel):
    raw_event_id: uuid.UUID
    external_event_id: str | None = None
    accepted: bool
    duplicate: bool = False


class IngestionResponse(BaseModel):
    accepted: int
    duplicates: int
    events: list[IngestedEventRead]


class BehavioralEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    raw_event_id: uuid.UUID | None = None
    event_kind: EventKind
    source_type: SourceType | None = None
    started_at: datetime
    ended_at: datetime | None = None
    duration_seconds: int | None = None
    title: str | None = None
    url: str | None = None
    domain: str | None = None
    activity_label: str | None = None
    topic: str | None = None
    category: ActivityCategory
    productivity_score: int | None = None
    confidence: float | None = None
    classification_method: ClassificationMethod
    metadata: dict[str, object] | None = None
    created_at: datetime
    updated_at: datetime
