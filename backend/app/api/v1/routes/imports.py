from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.api.v1.routes.auth import get_current_user
from app.core.config import Settings, get_settings
from app.core.encryption import (
    AssociatedData,
    FieldEncryptionConfig,
    FieldEncryptor,
    sha256_bytes,
)
from app.db.session import get_db_session
from app.models.enums import JobStatus, PrivacyLevel, ProcessingStatus, SourceType
from app.models.events import RawEvent
from app.models.imports import ImportJob
from app.models.user import User
from app.repositories.import_jobs import ImportJobRepository
from app.repositories.raw_events import RawEventRepository
from app.repositories.user_sources import UserSourceRepository
from app.schemas.imports import ImportJobResponse
from app.services.google_history_service import (
    ImportLimitExceededError,
    UnsupportedImportFormatError,
    parse_google_history_upload,
    payload_sha256,
)
from app.services.queue_outbox_service import QueueOutboxService

router = APIRouter(prefix="/imports", tags=["imports"])
GOOGLE_HISTORY_SOURCE_EXTERNAL_ID = "google-history-import"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _encryptor(settings: Settings) -> FieldEncryptor:
    if not settings.field_encryption_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="field encryption is not configured",
        )
    config = FieldEncryptionConfig.from_base64_keys(
        active_key_id=settings.active_field_encryption_key_id,
        keys={settings.active_field_encryption_key_id: settings.field_encryption_key},
    )
    return FieldEncryptor(config)


async def _uploaded_file_from_request(request: Request) -> UploadFile:
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="file is required"
        )
    return upload


@router.post(
    "/google-history",
    response_model=ImportJobResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_google_history(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ImportJob:
    upload = await _uploaded_file_from_request(request)
    filename = upload.filename or "google-history-import"
    try:
        data = await upload.read(settings.import_upload_max_bytes + 1)
        parsed = parse_google_history_upload(
            data,
            filename=filename,
            max_bytes=settings.import_upload_max_bytes,
            max_rows=settings.import_max_rows,
        )
    except (UnsupportedImportFormatError, ImportLimitExceededError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.error_code, "message": str(exc)},
        ) from exc
    finally:
        await upload.close()

    encryptor = _encryptor(settings)
    source = await UserSourceRepository(session).get_or_create_source(
        user_id=current_user.id,
        source_type=SourceType.GOOGLE_HISTORY,
        external_id=GOOGLE_HISTORY_SOURCE_EXTERNAL_ID,
        display_name="Google History Import",
    )
    job = ImportJob(
        user_id=current_user.id,
        source_id=source.id,
        import_type=parsed.import_type,
        status=JobStatus.PROCESSING,
        input_filename=filename[:255],
        input_sha256=sha256_bytes(data),
        events_created=0,
        events_ignored=0,
    )
    await ImportJobRepository(session).add(job)

    raw_events = RawEventRepository(session)
    queue = QueueOutboxService()
    received_at = _utcnow()
    for event in parsed.events:
        existing = await raw_events.get_by_source_external_event_id(
            source_id=source.id, external_event_id=event.external_event_id
        )
        if existing is not None:
            job.events_ignored += 1
            continue
        raw_event_id = uuid.uuid4()
        payload_bytes = json.dumps(
            event.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        encrypted = encryptor.encrypt(
            payload_bytes,
            AssociatedData(
                table_name="raw_events",
                column_name="payload_encrypted",
                row_id=str(raw_event_id),
                user_id=str(current_user.id),
            ),
        )
        raw_event = RawEvent(
            id=raw_event_id,
            user_id=current_user.id,
            source_id=source.id,
            source_type=SourceType.GOOGLE_HISTORY,
            external_event_id=event.external_event_id,
            event_type="google_history_item",
            occurred_at=event.occurred_at,
            received_at=received_at,
            payload_encrypted=encrypted,
            payload_sha256=payload_sha256(event.payload),
            confidence=Decimal("0.650"),
            privacy_level=PrivacyLevel.IMPORT_HISTORY,
            processing_status=ProcessingStatus.PENDING,
        )
        await raw_events.add(raw_event)
        await queue.enqueue_raw_event(session, raw_event.id)
        job.events_created += 1

    job.status = JobStatus.COMPLETED
    await session.commit()
    await session.refresh(job)
    # Do not retain uploaded content beyond parsing/persistence of encrypted per-event payloads.
    del data
    return job


@router.get("/{job_id}", response_model=ImportJobResponse)
async def get_import_job(
    job_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ImportJob:
    job = await ImportJobRepository(session).get_for_user(job_id=job_id, user_id=current_user.id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="import job not found")
    return job
