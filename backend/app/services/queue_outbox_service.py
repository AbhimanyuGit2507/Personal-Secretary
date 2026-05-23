from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Select, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.communication import OutboxMessage
from app.models.enums import (
    JobStatus,
    OutboxStatus,
    ProcessingStatus,
    QueueOutboxStatus,
    WindowStatus,
)
from app.models.events import RawEvent
from app.models.privacy import DataDeletionJob, DataExportJob
from app.models.queue import QueueOutbox
from app.models.sessions import SessionRebuildWindow

RAW_EVENTS_STREAM = "raw-events"
SESSION_REBUILD_STREAM = "session-rebuild"
OUTBOX_WHATSAPP_STREAM = "outbox-whatsapp"
MAINTENANCE_STREAM = "maintenance"

DEFAULT_MAX_JOB_ATTEMPTS = 5
DEFAULT_RETRY_BASE_SECONDS = 30
DEFAULT_CLAIM_LIMIT = 100


@dataclass(frozen=True)
class ReconciliationSummary:
    raw_events: int = 0
    outbox_messages: int = 0
    session_rebuild_windows: int = 0
    maintenance_jobs: int = 0

    @property
    def total(self) -> int:
        return (
            self.raw_events
            + self.outbox_messages
            + self.session_rebuild_windows
            + self.maintenance_jobs
        )


def utcnow() -> datetime:
    return datetime.now(UTC)


def dedupe_key_for_raw_event(raw_event_id: uuid.UUID | str) -> str:
    return f"{RAW_EVENTS_STREAM}:{raw_event_id}"


def dedupe_key_for_session_rebuild(window_id: uuid.UUID | str) -> str:
    return f"{SESSION_REBUILD_STREAM}:{window_id}"


def dedupe_key_for_outbox_whatsapp(message_id: uuid.UUID | str) -> str:
    return f"{OUTBOX_WHATSAPP_STREAM}:{message_id}"


def dedupe_key_for_maintenance(job_type: str, job_id: uuid.UUID | str) -> str:
    return f"{MAINTENANCE_STREAM}:{job_type}:{job_id}"


def _jsonable_uuid(value: uuid.UUID | str) -> str:
    return str(value)


def raw_event_payload(raw_event_id: uuid.UUID | str) -> dict[str, str]:
    return {"raw_event_id": _jsonable_uuid(raw_event_id)}


def session_rebuild_payload(window_id: uuid.UUID | str) -> dict[str, str]:
    return {"session_rebuild_window_id": _jsonable_uuid(window_id)}


def outbox_whatsapp_payload(message_id: uuid.UUID | str) -> dict[str, str]:
    return {"outbox_message_id": _jsonable_uuid(message_id)}


def maintenance_payload(job_type: str, job_id: uuid.UUID | str) -> dict[str, str]:
    return {"job_type": job_type, "job_id": _jsonable_uuid(job_id)}


class QueueOutboxService:
    """Transactional PostgreSQL outbox helpers used by API and worker code.

    Callers create domain records and enqueue the matching outbox row in the same
    SQLAlchemy transaction. Publishing to Redis is deliberately separate.
    """

    def __init__(
        self,
        *,
        max_job_attempts: int = DEFAULT_MAX_JOB_ATTEMPTS,
        retry_base_seconds: int = DEFAULT_RETRY_BASE_SECONDS,
    ) -> None:
        self.max_job_attempts = max_job_attempts
        self.retry_base_seconds = retry_base_seconds

    async def enqueue(
        self,
        session: AsyncSession,
        *,
        stream_name: str,
        dedupe_key: str,
        payload: dict[str, Any],
        available_at: datetime | None = None,
    ) -> QueueOutbox:
        existing = await self.get_by_dedupe_key(
            session, stream_name=stream_name, dedupe_key=dedupe_key
        )
        if existing is not None:
            return existing

        insert_statement = (
            pg_insert(QueueOutbox)
            .values(
                stream_name=stream_name,
                dedupe_key=dedupe_key,
                payload=payload,
                status=QueueOutboxStatus.PENDING,
                available_at=available_at or utcnow(),
            )
            .on_conflict_do_nothing(
                constraint="uq_queue_outbox_stream_dedupe",
            )
            .returning(QueueOutbox.id)
        )
        inserted_id = await session.scalar(insert_statement)
        if inserted_id is not None:
            inserted = await session.get(QueueOutbox, inserted_id)
            if inserted is not None:
                return inserted

        # Another concurrent transaction inserted the same dedupe key first.
        concurrent = await self.get_by_dedupe_key(
            session, stream_name=stream_name, dedupe_key=dedupe_key
        )
        if concurrent is None:
            raise RuntimeError("queue_outbox insert did not return or find a row")
        return concurrent

    async def enqueue_raw_event(
        self, session: AsyncSession, raw_event_id: uuid.UUID | str
    ) -> QueueOutbox:
        return await self.enqueue(
            session,
            stream_name=RAW_EVENTS_STREAM,
            dedupe_key=dedupe_key_for_raw_event(raw_event_id),
            payload=raw_event_payload(raw_event_id),
        )

    async def enqueue_session_rebuild(
        self, session: AsyncSession, window_id: uuid.UUID | str
    ) -> QueueOutbox:
        return await self.enqueue(
            session,
            stream_name=SESSION_REBUILD_STREAM,
            dedupe_key=dedupe_key_for_session_rebuild(window_id),
            payload=session_rebuild_payload(window_id),
        )

    async def enqueue_outbox_whatsapp(
        self, session: AsyncSession, message_id: uuid.UUID | str
    ) -> QueueOutbox:
        return await self.enqueue(
            session,
            stream_name=OUTBOX_WHATSAPP_STREAM,
            dedupe_key=dedupe_key_for_outbox_whatsapp(message_id),
            payload=outbox_whatsapp_payload(message_id),
        )

    async def enqueue_maintenance(
        self, session: AsyncSession, *, job_type: str, job_id: uuid.UUID | str
    ) -> QueueOutbox:
        return await self.enqueue(
            session,
            stream_name=MAINTENANCE_STREAM,
            dedupe_key=dedupe_key_for_maintenance(job_type, job_id),
            payload=maintenance_payload(job_type, job_id),
        )

    async def get_by_dedupe_key(
        self, session: AsyncSession, *, stream_name: str, dedupe_key: str
    ) -> QueueOutbox | None:
        return cast(
            QueueOutbox | None,
            await session.scalar(
                select(QueueOutbox).where(
                    QueueOutbox.stream_name == stream_name,
                    QueueOutbox.dedupe_key == dedupe_key,
                )
            ),
        )

    def claim_pending_statement(
        self, *, limit: int = DEFAULT_CLAIM_LIMIT
    ) -> Select[tuple[QueueOutbox]]:
        """Statement using PostgreSQL FOR UPDATE SKIP LOCKED for concurrent dispatchers."""

        return (
            select(QueueOutbox)
            .where(
                QueueOutbox.status == QueueOutboxStatus.PENDING,
                QueueOutbox.available_at <= func.now(),
            )
            .order_by(QueueOutbox.available_at, QueueOutbox.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )

    async def claim_pending(
        self, session: AsyncSession, *, limit: int = DEFAULT_CLAIM_LIMIT
    ) -> list[QueueOutbox]:
        rows = list((await session.scalars(self.claim_pending_statement(limit=limit))).all())
        now = utcnow()
        for row in rows:
            if row.attempt_count >= self.max_job_attempts:
                row.status = QueueOutboxStatus.FAILED
                row.last_error = "max publish attempts exceeded"
                row.available_at = now
        return [row for row in rows if row.status == QueueOutboxStatus.PENDING]

    async def mark_published(self, session: AsyncSession, row: QueueOutbox) -> None:
        row.status = QueueOutboxStatus.PUBLISHED
        row.published_at = utcnow()
        row.last_error = None
        await session.flush()

    async def mark_publish_failed(
        self, session: AsyncSession, row: QueueOutbox, error: str
    ) -> None:
        row.attempt_count += 1
        row.last_error = error[:1000]
        if row.attempt_count >= self.max_job_attempts:
            row.status = QueueOutboxStatus.FAILED
        else:
            delay_seconds = self.retry_base_seconds * (2 ** max(row.attempt_count - 1, 0))
            row.status = QueueOutboxStatus.PENDING
            row.available_at = utcnow() + timedelta(seconds=delay_seconds)
        await session.flush()

    async def record_worker_failure(
        self, session: AsyncSession, *, outbox_id: uuid.UUID | str | None, error: str
    ) -> bool:
        """Increment durable worker attempts. Return True when job should be dead-letter acked."""

        if outbox_id is None:
            return False
        try:
            parsed_outbox_id = uuid.UUID(str(outbox_id))
        except ValueError:
            return False
        row = await session.get(QueueOutbox, parsed_outbox_id)
        if row is None:
            return False
        row.attempt_count += 1
        row.last_error = error[:1000]
        if row.attempt_count >= self.max_job_attempts:
            row.status = QueueOutboxStatus.FAILED
            await session.flush()
            return True
        await session.flush()
        return False

    async def reconcile_entity_state(
        self, session: AsyncSession, *, now: datetime | None = None, limit: int = 500
    ) -> ReconciliationSummary:
        """Recreate missing queue rows from durable entity state.

        This intentionally does not rely on missing Redis messages; it scans source
        tables whose state still requires work and enqueues deterministic dedupe keys.
        """

        current_time = now or utcnow()
        raw_count = await self._reconcile_raw_events(session, limit=limit)
        outbox_count = await self._reconcile_outbox_messages(
            session, current_time=current_time, limit=limit
        )
        window_count = await self._reconcile_session_rebuild_windows(session, limit=limit)
        maintenance_count = await self._reconcile_maintenance_jobs(session, limit=limit)
        return ReconciliationSummary(raw_count, outbox_count, window_count, maintenance_count)

    async def _reconcile_raw_events(self, session: AsyncSession, *, limit: int) -> int:
        rows = list(
            (
                await session.scalars(
                    select(RawEvent.id)
                    .where(RawEvent.processing_status == ProcessingStatus.PENDING)
                    .order_by(RawEvent.received_at, RawEvent.id)
                    .limit(limit)
                )
            ).all()
        )
        for raw_event_id in rows:
            await self.enqueue_raw_event(session, raw_event_id)
        return len(rows)

    async def _reconcile_outbox_messages(
        self, session: AsyncSession, *, current_time: datetime, limit: int
    ) -> int:
        rows = list(
            (
                await session.scalars(
                    select(OutboxMessage.id)
                    .where(
                        OutboxMessage.status.in_(
                            [OutboxStatus.QUEUED, OutboxStatus.UNKNOWN_AFTER_SEND]
                        ),
                        or_(
                            OutboxMessage.next_attempt_at.is_(None),
                            OutboxMessage.next_attempt_at <= current_time,
                        ),
                    )
                    .order_by(OutboxMessage.created_at, OutboxMessage.id)
                    .limit(limit)
                )
            ).all()
        )
        for message_id in rows:
            await self.enqueue_outbox_whatsapp(session, message_id)
        return len(rows)

    async def _reconcile_session_rebuild_windows(self, session: AsyncSession, *, limit: int) -> int:
        rows = list(
            (
                await session.scalars(
                    select(SessionRebuildWindow.id)
                    .where(
                        SessionRebuildWindow.status.in_([WindowStatus.PENDING, WindowStatus.FAILED])
                    )
                    .order_by(SessionRebuildWindow.affected_start, SessionRebuildWindow.id)
                    .limit(limit)
                )
            ).all()
        )
        for window_id in rows:
            await self.enqueue_session_rebuild(session, window_id)
        return len(rows)

    async def _reconcile_maintenance_jobs(self, session: AsyncSession, *, limit: int) -> int:
        export_ids = list(
            (
                await session.scalars(
                    select(DataExportJob.id)
                    .where(DataExportJob.status == JobStatus.QUEUED)
                    .order_by(DataExportJob.created_at, DataExportJob.id)
                    .limit(limit)
                )
            ).all()
        )
        deletion_ids = list(
            (
                await session.scalars(
                    select(DataDeletionJob.id)
                    .where(DataDeletionJob.status == JobStatus.QUEUED)
                    .order_by(DataDeletionJob.created_at, DataDeletionJob.id)
                    .limit(max(limit - len(export_ids), 0))
                )
            ).all()
        )
        for job_id in export_ids:
            await self.enqueue_maintenance(session, job_type="data_export", job_id=job_id)
        for job_id in deletion_ids:
            await self.enqueue_maintenance(session, job_type="data_deletion", job_id=job_id)
        return len(export_ids) + len(deletion_ids)
