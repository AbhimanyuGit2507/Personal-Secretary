from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import QueueOutboxStatus


class QueueOutbox(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "queue_outbox"
    __table_args__ = (
        UniqueConstraint("stream_name", "dedupe_key", name="uq_queue_outbox_stream_dedupe"),
        Index("ix_queue_outbox_status_available_at", "status", "available_at"),
        Index("ix_queue_outbox_stream_name_status", "stream_name", "status"),
    )

    stream_name: Mapped[str] = mapped_column(String(100), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[QueueOutboxStatus] = mapped_column(
        enum_type(QueueOutboxStatus, "queue_outbox_status"),
        nullable=False,
        default=QueueOutboxStatus.PENDING,
        server_default="pending",
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text)
