from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import (
    ActivityCategory,
    ClassificationMethod,
    EventKind,
    PrivacyLevel,
    ProcessingStatus,
    SourceType,
)


class RawEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "raw_events"
    __table_args__ = (
        Index(
            "uq_raw_events_source_external_event",
            "source_id",
            "external_event_id",
            unique=True,
            postgresql_where=text("external_event_id IS NOT NULL"),
        ),
        Index("ix_raw_events_user_id_occurred_at", "user_id", "occurred_at"),
        Index("ix_raw_events_processing_status_received_at", "processing_status", "received_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_sources.id", ondelete="CASCADE"), nullable=False
    )
    source_type: Mapped[SourceType] = mapped_column(
        enum_type(SourceType, "source_type"), nullable=False
    )
    external_event_id: Mapped[str | None] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload_encrypted: Mapped[bytes] = mapped_column(BYTEA, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    privacy_level: Mapped[PrivacyLevel] = mapped_column(
        enum_type(PrivacyLevel, "privacy_level"), nullable=False
    )
    processing_status: Mapped[ProcessingStatus] = mapped_column(
        enum_type(ProcessingStatus, "processing_status"),
        nullable=False,
        default=ProcessingStatus.PENDING,
        server_default="pending",
    )
    processing_error: Mapped[str | None] = mapped_column(Text)


class BehavioralEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "behavioral_events"
    __table_args__ = (
        CheckConstraint(
            "productivity_score >= 0 AND productivity_score <= 100", name="productivity_score_range"
        ),
        Index("ix_behavioral_events_user_id_started_at", "user_id", "started_at"),
        Index("ix_behavioral_events_user_id_domain", "user_id", "domain"),
        Index("ix_behavioral_events_user_id_category", "user_id", "category"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    raw_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("raw_events.id", ondelete="SET NULL"), unique=True
    )
    event_kind: Mapped[EventKind] = mapped_column(
        enum_type(EventKind, "event_kind"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    title_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
    url_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
    domain: Mapped[str | None] = mapped_column(String(255))
    activity_label: Mapped[str | None] = mapped_column(String(255))
    topic: Mapped[str | None] = mapped_column(String(255))
    category: Mapped[ActivityCategory] = mapped_column(
        enum_type(ActivityCategory, "activity_category"), nullable=False
    )
    productivity_score: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    classification_method: Mapped[ClassificationMethod] = mapped_column(
        enum_type(ClassificationMethod, "classification_method"), nullable=False
    )
    metadata_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
