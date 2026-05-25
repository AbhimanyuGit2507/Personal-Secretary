from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.communication import OutboxMessage
from app.models.enums import JobStatus, OutboxStatus, ProcessingStatus, WindowStatus
from app.models.events import RawEvent
from app.models.privacy import DataDeletionJob, DataExportJob
from app.models.sessions import SessionRebuildWindow
from app.services.evolution_service import (
    EvolutionClient,
    EvolutionOutboxSender,
    field_encryptor_from_settings,
)
from app.services.normalization_service import make_normalization_service
from app.services.privacy_service import complete_data_deletion, complete_data_export
from app.services.queue_outbox_service import (
    MAINTENANCE_STREAM,
    OUTBOX_WHATSAPP_STREAM,
    RAW_EVENTS_STREAM,
    SESSION_REBUILD_STREAM,
)
from app.services.session_reconstruction import SessionReconstructionService


@dataclass(frozen=True)
class JobMessage:
    stream_name: str
    message_id: str
    outbox_id: str | None
    dedupe_key: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class JobContext:
    session: AsyncSession
    message: JobMessage


JobHandler = Callable[[JobContext], Awaitable[None]]


class JobRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, stream_name: str, handler: JobHandler) -> None:
        self._handlers[stream_name] = handler

    def handler_for(self, stream_name: str) -> JobHandler:
        try:
            return self._handlers[stream_name]
        except KeyError as exc:
            raise UnknownJobStreamError(stream_name) from exc


class UnknownJobStreamError(RuntimeError):
    pass


async def raw_event_foundation_handler(context: JobContext) -> None:
    raw_event_id = context.message.payload.get("raw_event_id")
    if raw_event_id is None:
        raise ValueError("raw-events payload missing raw_event_id")
    raw_event = await context.session.get(RawEvent, raw_event_id)
    if raw_event is None:
        return
    if raw_event.processing_status == ProcessingStatus.PROCESSED:
        return
    settings = get_settings()
    service = make_normalization_service(field_encryptor_from_settings(settings), context.session)
    try:
        await service.normalize_raw_event(context.session, raw_event)
    except Exception as exc:
        raw_event.processing_status = ProcessingStatus.FAILED
        raw_event.processing_error = exc.__class__.__name__
        raise
    raw_event.processing_status = ProcessingStatus.PROCESSED
    raw_event.processing_error = None


async def session_rebuild_foundation_handler(context: JobContext) -> None:
    window_id = context.message.payload.get("session_rebuild_window_id")
    if window_id is None:
        raise ValueError("session-rebuild payload missing session_rebuild_window_id")
    window = await context.session.get(SessionRebuildWindow, window_id)
    if window is None:
        return
    if window.status == WindowStatus.COMPLETED:
        return
    settings = get_settings()
    service = SessionReconstructionService(
        session_gap_minutes=settings.session_gap_minutes,
        short_distraction_seconds=settings.short_distraction_seconds,
    )
    try:
        await service.rebuild_window(context.session, window)
    except Exception:
        window.status = WindowStatus.FAILED
        raise


async def outbox_whatsapp_foundation_handler(context: JobContext) -> None:
    message_id = context.message.payload.get("outbox_message_id")
    if message_id is None:
        raise ValueError("outbox-whatsapp payload missing outbox_message_id")
    message = await context.session.get(OutboxMessage, message_id)
    if message is None:
        return
    if message.status in {OutboxStatus.SENT, OutboxStatus.FAILED} or message.provider_message_id:
        return
    settings = get_settings()
    client = EvolutionClient(
        base_url=settings.evolution_base_url,
        instance=settings.evolution_instance,
        api_key=settings.evolution_api_key,
        timeout_seconds=settings.evolution_timeout_seconds,
    )
    sender = EvolutionOutboxSender(
        session=context.session,
        client=client,
        encryptor=field_encryptor_from_settings(settings),
    )
    await sender.send_message(message_id)


async def maintenance_foundation_handler(context: JobContext) -> None:
    job_type = context.message.payload.get("job_type")
    job_id = context.message.payload.get("job_id")
    if job_id is None:
        raise ValueError("maintenance payload missing job_id")
    job_uuid = uuid.UUID(str(job_id))
    job: DataExportJob | DataDeletionJob | None
    if job_type == "data_export":
        job = await context.session.get(DataExportJob, job_uuid)
    elif job_type == "data_deletion":
        job = await context.session.get(DataDeletionJob, job_uuid)
    else:
        raise ValueError("maintenance payload has unsupported job_type")
    if job is None or job.status == JobStatus.COMPLETED:
        return
    try:
        if isinstance(job, DataExportJob):
            await complete_data_export(context.session, job)
        else:
            await complete_data_deletion(context.session, job)
    except Exception as exc:
        job.status = JobStatus.FAILED
        job.error_message = exc.__class__.__name__
        raise


async def persist_domain_failure(
    session: AsyncSession, message: JobMessage, error_class: str
) -> None:
    """Persist entity failure state after the worker transaction rolls back."""
    if message.stream_name == RAW_EVENTS_STREAM:
        raw_event_id = message.payload.get("raw_event_id")
        if raw_event_id is None:
            return
        raw_event = await session.get(RawEvent, raw_event_id)
        if raw_event is not None and raw_event.processing_status != ProcessingStatus.PROCESSED:
            raw_event.processing_status = ProcessingStatus.FAILED
            raw_event.processing_error = error_class
    elif message.stream_name == SESSION_REBUILD_STREAM:
        window_id = message.payload.get("session_rebuild_window_id")
        if window_id is None:
            return
        window = await session.get(SessionRebuildWindow, window_id)
        if window is not None and window.status != WindowStatus.COMPLETED:
            window.status = WindowStatus.FAILED
    elif message.stream_name == MAINTENANCE_STREAM:
        job_type = message.payload.get("job_type")
        job_id = message.payload.get("job_id")
        if job_id is None:
            return
        job_uuid = uuid.UUID(str(job_id))
        job: DataExportJob | DataDeletionJob | None
        if job_type == "data_export":
            job = await session.get(DataExportJob, job_uuid)
        elif job_type == "data_deletion":
            job = await session.get(DataDeletionJob, job_uuid)
        else:
            return
        if job is not None and job.status != JobStatus.COMPLETED:
            job.status = JobStatus.FAILED
            job.error_message = error_class


def default_job_registry() -> JobRegistry:
    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, raw_event_foundation_handler)
    registry.register(SESSION_REBUILD_STREAM, session_rebuild_foundation_handler)
    registry.register(OUTBOX_WHATSAPP_STREAM, outbox_whatsapp_foundation_handler)
    registry.register(MAINTENANCE_STREAM, maintenance_foundation_handler)
    return registry
