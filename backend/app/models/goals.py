from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import BYTEA, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import GoalStatus, GoalType, Priority


class Goal(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "goals"
    __table_args__ = (
        Index("ix_goals_user_id_target_date", "user_id", "target_date"),
        Index("ix_goals_user_id_status", "user_id", "status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("behavioral_events.id", ondelete="SET NULL"), unique=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
    topic: Mapped[str | None] = mapped_column(String(255))
    goal_type: Mapped[GoalType] = mapped_column(enum_type(GoalType, "goal_type"), nullable=False)
    target_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[GoalStatus] = mapped_column(
        enum_type(GoalStatus, "goal_status"),
        nullable=False,
        default=GoalStatus.ACTIVE,
        server_default="active",
    )
    priority: Mapped[Priority] = mapped_column(
        enum_type(Priority, "priority"),
        nullable=False,
        default=Priority.MEDIUM,
        server_default="medium",
    )
    parsed_from_text_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
