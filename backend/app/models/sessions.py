from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import ActivityCategory, RebuildReason, SessionType, WindowStatus


class ActivitySession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "activity_sessions"
    __table_args__ = (
        Index("ix_activity_sessions_user_id_started_at", "user_id", "started_at"),
        Index("ix_activity_sessions_user_id_category", "user_id", "category"),
        Index(
            "ix_activity_sessions_user_id_rebuild_window",
            "user_id",
            "rebuild_window_start",
            "rebuild_window_end",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_type: Mapped[SessionType] = mapped_column(
        enum_type(SessionType, "session_type"), nullable=False
    )
    topic: Mapped[str | None] = mapped_column(String(255))
    category: Mapped[ActivityCategory] = mapped_column(
        enum_type(ActivityCategory, "activity_category"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    reconstruction_method: Mapped[str | None] = mapped_column(String(100))
    summary: Mapped[str | None] = mapped_column(Text)
    rebuild_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rebuild_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class ActivitySessionEvent(Base):
    __tablename__ = "activity_session_events"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("activity_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    behavioral_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("behavioral_events.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class SessionRebuildWindow(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "session_rebuild_windows"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "affected_start",
            "affected_end",
            "reason",
            name="uq_session_rebuild_windows_user_window_reason",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    affected_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    affected_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[RebuildReason] = mapped_column(
        enum_type(RebuildReason, "rebuild_reason"), nullable=False
    )
    status: Mapped[WindowStatus] = mapped_column(
        enum_type(WindowStatus, "window_status"),
        nullable=False,
        default=WindowStatus.PENDING,
        server_default="pending",
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
