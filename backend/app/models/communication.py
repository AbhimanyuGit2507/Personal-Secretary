from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import BYTEA, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import MessageDirection, OutboxChannel, OutboxStatus


class WhatsAppMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "whatsapp_messages"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_sources.id", ondelete="CASCADE"), nullable=False
    )
    evolution_message_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    direction: Mapped[MessageDirection] = mapped_column(
        enum_type(MessageDirection, "message_direction"), nullable=False
    )
    message_type: Mapped[str] = mapped_column(String(100), nullable=False)
    body_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivery_status: Mapped[str | None] = mapped_column(String(100))
    raw_payload_encrypted: Mapped[bytes | None] = mapped_column(BYTEA)


class OutboxMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "outbox_messages"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[OutboxChannel] = mapped_column(
        enum_type(OutboxChannel, "outbox_channel"), nullable=False
    )
    recipient: Mapped[str] = mapped_column(String(255), nullable=False)
    template_key: Mapped[str | None] = mapped_column(String(255))
    body_encrypted: Mapped[bytes] = mapped_column(BYTEA, nullable=False)
    status: Mapped[OutboxStatus] = mapped_column(
        enum_type(OutboxStatus, "outbox_status"),
        nullable=False,
        default=OutboxStatus.QUEUED,
        server_default="queued",
    )
    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    provider_idempotency_key: Mapped[str | None] = mapped_column(String(255))
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
