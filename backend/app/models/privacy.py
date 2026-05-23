from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import DeleteScope, JobStatus, RawRetentionMode


class PrivacySetting(Base):
    __tablename__ = "privacy_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    raw_retention_mode: Mapped[RawRetentionMode] = mapped_column(
        enum_type(RawRetentionMode, "raw_retention_mode"),
        nullable=False,
        default=RawRetentionMode.MAX_ANALYTICS,
        server_default="max_analytics",
    )
    raw_retention_days: Mapped[int | None] = mapped_column(Integer)
    encrypt_raw_payloads: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    redact_credential_url_params: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class DataExportJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "data_export_jobs"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[JobStatus] = mapped_column(
        enum_type(JobStatus, "job_status"),
        nullable=False,
        default=JobStatus.QUEUED,
        server_default="queued",
    )
    artifact_path: Mapped[str | None] = mapped_column(String(1024))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)


class DataDeletionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "data_deletion_jobs"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[JobStatus] = mapped_column(
        enum_type(JobStatus, "job_status"),
        nullable=False,
        default=JobStatus.QUEUED,
        server_default="queued",
    )
    delete_scope: Mapped[DeleteScope] = mapped_column(
        enum_type(DeleteScope, "delete_scope"), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
