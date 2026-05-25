from __future__ import annotations

import json
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.communication import OutboxMessage, WhatsAppMessage
from app.models.enums import DeleteScope, JobStatus
from app.models.events import BehavioralEvent, RawEvent
from app.models.goals import Goal
from app.models.privacy import DataDeletionJob, DataExportJob
from app.models.sessions import ActivitySession, SessionRebuildWindow

EXPORT_EXPIRY_DAYS = 7


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def _row_payload(row: Any) -> dict[str, Any]:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


async def complete_data_export(
    session: AsyncSession,
    job: DataExportJob,
    *,
    export_dir: Path | None = None,
    now: datetime | None = None,
) -> None:
    job.status = JobStatus.PROCESSING
    timestamp = now or datetime.now(UTC)
    payload: dict[str, Any] = {"user_id": str(job.user_id), "exported_at": _json_default(timestamp)}
    for name, model in (
        ("raw_events", RawEvent),
        ("behavioral_events", BehavioralEvent),
        ("goals", Goal),
        ("activity_sessions", ActivitySession),
        ("session_rebuild_windows", SessionRebuildWindow),
        ("whatsapp_messages", WhatsAppMessage),
        ("outbox_messages", OutboxMessage),
    ):
        rows = (
            (await session.execute(select(model).where(model.user_id == job.user_id)))
            .scalars()
            .all()
        )
        payload[name] = [_row_payload(row) for row in rows]

    target_dir = export_dir or Path(tempfile.gettempdir()) / "personal-secretary-exports"
    target_dir.mkdir(parents=True, exist_ok=True)
    artifact = target_dir / f"data-export-{job.id}.json"
    artifact.write_text(
        json.dumps(payload, default=_json_default, sort_keys=True), encoding="utf-8"
    )
    job.artifact_path = str(artifact)
    job.expires_at = timestamp + timedelta(days=EXPORT_EXPIRY_DAYS)
    job.status = JobStatus.COMPLETED
    job.error_message = None


async def complete_data_deletion(session: AsyncSession, job: DataDeletionJob) -> None:
    job.status = JobStatus.PROCESSING
    filters = [RawEvent.user_id == job.user_id]
    behavior_filters = [BehavioralEvent.user_id == job.user_id]
    if job.delete_scope is DeleteScope.DATE_RANGE:
        filters.extend(
            [RawEvent.occurred_at >= job.started_at, RawEvent.occurred_at < job.ended_at]
        )
        behavior_filters.extend(
            [
                BehavioralEvent.started_at >= job.started_at,
                BehavioralEvent.started_at < job.ended_at,
            ]
        )

    if job.delete_scope is DeleteScope.RAW_PAYLOADS:
        await session.execute(delete(RawEvent).where(*filters))
    elif job.delete_scope is DeleteScope.DATE_RANGE:
        await session.execute(delete(BehavioralEvent).where(*behavior_filters))
        await session.execute(delete(RawEvent).where(*filters))
    else:
        for model in (
            SessionRebuildWindow,
            ActivitySession,
            Goal,
            BehavioralEvent,
            RawEvent,
            WhatsAppMessage,
            OutboxMessage,
        ):
            await session.execute(delete(model).where(model.user_id == job.user_id))
    job.status = JobStatus.COMPLETED
    job.error_message = None
