from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.encryption import (
    AssociatedData,
    FieldEncryptor,
    canonical_json_sha256,
)
from app.core.encryption import (
    encryptor_from_settings as core_encryptor_from_settings,
)
from app.core.privacy import redact_credential_url_params
from app.core.security import utc_now
from app.models.enums import PrivacyLevel, SourceType
from app.models.events import BehavioralEvent
from app.models.user import User, UserSource
from app.repositories.raw_events import (
    BehavioralEventRepository,
    IngestionSourceRepository,
    RawEventRepository,
)
from app.schemas.events import (
    BehavioralEventRead,
    BrowserEventInput,
    IngestedEventRead,
    ManualEventRequest,
)
from app.services.queue_outbox_service import QueueOutboxService

MAX_BATCH_SIZE_DEFAULT = 100
MAX_DURATION_SECONDS_DEFAULT = 24 * 60 * 60

FORBIDDEN_URL_SCHEMES = frozenset({"chrome", "file", "about", "chrome-extension", "moz-extension"})
PASSWORD_MANAGER_EXTENSION_HINTS = frozenset(
    {"1password", "bitwarden", "lastpass", "dashlane", "keeper", "roboform", "nordpass"}
)


@dataclass(frozen=True)
class CanonicalBrowserUrl:
    sanitized_url: str
    domain: str


class IngestionValidationError(ValueError):
    """Raised when an ingestion payload violates collection boundaries."""


class IngestionRateLimiter:
    """Simple per-process fixed-window ingestion rate limiter.

    The limiter intentionally avoids Redis so event durability is independent from queue
    availability. It is conservative for a single API process and can be replaced by a
    distributed limiter later without changing route/service call sites.
    """

    _counters: dict[tuple[uuid.UUID, uuid.UUID | None, int], int] = {}

    def __init__(self, *, enabled: bool = False, per_minute: int = 600) -> None:
        self.enabled = enabled
        self.per_minute = per_minute

    async def check(self, *, user_id: uuid.UUID, source_id: uuid.UUID | None = None) -> None:
        if not self.enabled:
            return
        window = int(time.time() // 60)
        key = (user_id, source_id, window)
        current = self._counters.get(key, 0)
        if current >= self.per_minute:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="ingestion rate limit exceeded",
            )
        self._counters[key] = current + 1


@dataclass(frozen=True)
class IngestionResult:
    events: list[IngestedEventRead]

    @property
    def accepted(self) -> int:
        return sum(1 for event in self.events if event.accepted and not event.duplicate)

    @property
    def duplicates(self) -> int:
        return sum(1 for event in self.events if event.duplicate)


def encryptor_from_settings(settings: Settings) -> FieldEncryptor:
    try:
        return core_encryptor_from_settings(settings)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="field encryption is not configured",
        ) from exc


def canonicalize_browser_url(url: str) -> CanonicalBrowserUrl:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in FORBIDDEN_URL_SCHEMES or scheme not in {"http", "https"}:
        raise IngestionValidationError("forbidden_url_scheme")
    host = (parts.hostname or "").strip(".").lower()
    if not host:
        raise IngestionValidationError("url_host_required")
    if scheme.endswith("extension") and any(
        hint in host for hint in PASSWORD_MANAGER_EXTENSION_HINTS
    ):
        raise IngestionValidationError("password_manager_extension_url_forbidden")
    if host.startswith("www."):
        host = host[4:]
    return CanonicalBrowserUrl(sanitized_url=redact_credential_url_params(url), domain=host)


def clamp_duration_seconds(
    *,
    started_at: datetime,
    ended_at: datetime | None,
    duration_seconds: int | None,
    max_seconds: int,
) -> int | None:
    if duration_seconds is None and ended_at is not None:
        duration_seconds = int((ended_at - started_at).total_seconds())
    if duration_seconds is None:
        return None
    return max(0, min(duration_seconds, max_seconds))


def ensure_aware(value: datetime, timezone_name: str) -> datetime:
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value
    try:
        timezone: tzinfo = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone = UTC
    return value.replace(tzinfo=timezone)


class IngestionService:
    def __init__(
        self,
        *,
        encryptor: FieldEncryptor,
        raw_events: RawEventRepository | None = None,
        sources: IngestionSourceRepository | None = None,
        queue_outbox: QueueOutboxService | None = None,
        max_duration_seconds: int = MAX_DURATION_SECONDS_DEFAULT,
    ) -> None:
        self.encryptor = encryptor
        self.raw_events = raw_events
        self.sources = sources
        self.queue_outbox = queue_outbox or QueueOutboxService()
        self.max_duration_seconds = max_duration_seconds

    def _raw_events(self, session: AsyncSession) -> RawEventRepository:
        return self.raw_events or RawEventRepository(session)

    def _sources(self, session: AsyncSession) -> IngestionSourceRepository:
        return self.sources or IngestionSourceRepository(session)

    async def _persist_raw_event(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        source_id: uuid.UUID,
        source_type: SourceType,
        external_event_id: str | None,
        event_type: str,
        occurred_at: datetime,
        received_at: datetime,
        payload: dict[str, Any],
        confidence: Decimal,
        privacy_level: PrivacyLevel,
    ) -> IngestedEventRead:
        raw_event_id = uuid.uuid4()
        encrypted_payload = self.encryptor.encrypt(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
            AssociatedData(
                table_name="raw_events",
                column_name="payload_encrypted",
                user_id=str(user_id),
                row_id=str(raw_event_id),
            ),
        )
        row, created = await self._raw_events(session).create_idempotent(
            raw_event_id=raw_event_id,
            user_id=user_id,
            source_id=source_id,
            source_type=source_type,
            external_event_id=external_event_id,
            event_type=event_type,
            occurred_at=occurred_at,
            received_at=received_at,
            payload_encrypted=encrypted_payload,
            payload_sha256=canonical_json_sha256(payload),
            confidence=confidence,
            privacy_level=privacy_level,
        )
        if created:
            await self.queue_outbox.enqueue_raw_event(session, row.id)
        return IngestedEventRead(
            raw_event_id=row.id,
            external_event_id=external_event_id,
            accepted=True,
            duplicate=not created,
        )

    async def ingest_browser_batch(
        self,
        session: AsyncSession,
        *,
        source: UserSource,
        events: list[BrowserEventInput],
    ) -> IngestionResult:
        if source.source_type != SourceType.CHROME_EXTENSION:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="API key is not authorized for browser ingestion",
            )

        output: list[IngestedEventRead] = []
        for event in events:
            canonical = canonicalize_browser_url(event.url)
            duration_seconds = clamp_duration_seconds(
                started_at=event.started_at,
                ended_at=event.ended_at,
                duration_seconds=event.duration_seconds,
                max_seconds=self.max_duration_seconds,
            )
            occurred_at = event.started_at
            payload = {
                "source": SourceType.CHROME_EXTENSION.value,
                "external_event_id": event.external_event_id,
                "url": canonical.sanitized_url,
                "title": event.title,
                "domain": canonical.domain,
                "started_at": event.started_at.isoformat(),
                "ended_at": event.ended_at.isoformat() if event.ended_at else None,
                "duration_seconds": duration_seconds,
                "idle": event.idle,
                "window_focused": event.window_focused,
                "metadata": event.metadata,
            }
            output.append(
                await self._persist_raw_event(
                    session,
                    user_id=source.user_id,
                    source_id=source.id,
                    source_type=SourceType.CHROME_EXTENSION,
                    external_event_id=event.external_event_id,
                    event_type="browser_activity",
                    occurred_at=occurred_at,
                    received_at=utc_now(),
                    payload=payload,
                    confidence=Decimal("0.950"),
                    privacy_level=PrivacyLevel.METADATA_ONLY,
                )
            )
        return IngestionResult(output)

    async def ingest_manual_log(
        self,
        session: AsyncSession,
        *,
        user: User,
        event: ManualEventRequest,
    ) -> IngestionResult:
        source = await self._sources(session).get_or_create_manual_source(user_id=user.id)
        now = utc_now()
        occurred_at = ensure_aware(event.occurred_at or event.started_at or now, user.timezone)
        started_at = (
            ensure_aware(event.started_at, user.timezone) if event.started_at else occurred_at
        )
        ended_at = ensure_aware(event.ended_at, user.timezone) if event.ended_at else None
        duration_seconds = clamp_duration_seconds(
            started_at=started_at,
            ended_at=ended_at,
            duration_seconds=event.duration_seconds,
            max_seconds=self.max_duration_seconds,
        )
        payload = {
            "source": SourceType.MANUAL.value,
            "external_event_id": event.external_event_id,
            "text": event.text,
            "occurred_at": occurred_at.isoformat(),
            "started_at": started_at.isoformat(),
            "ended_at": ended_at.isoformat() if ended_at else None,
            "duration_seconds": duration_seconds,
            "metadata": event.metadata,
        }
        persisted = await self._persist_raw_event(
            session,
            user_id=user.id,
            source_id=source.id,
            source_type=SourceType.MANUAL,
            external_event_id=event.external_event_id,
            event_type="manual_activity_log",
            occurred_at=occurred_at,
            received_at=now,
            payload=payload,
            confidence=Decimal("0.900"),
            privacy_level=PrivacyLevel.MANUAL_USER_TEXT,
        )
        return IngestionResult([persisted])


class BehavioralEventReadService:
    def __init__(
        self,
        *,
        encryptor: FieldEncryptor,
        repository: BehavioralEventRepository | None = None,
    ) -> None:
        self.encryptor = encryptor
        self.repository = repository

    def _repository(self, session: AsyncSession) -> BehavioralEventRepository:
        return self.repository or BehavioralEventRepository(session)

    async def list_events(
        self,
        session: AsyncSession,
        *,
        user: User,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        category: Any = None,
        source_type: SourceType | None = None,
        domain: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[BehavioralEventRead]:
        repository = self._repository(session)
        events = await repository.list_for_user(
            user_id=user.id,
            started_at=started_at,
            ended_at=ended_at,
            category=category,
            source_type=source_type,
            domain=domain,
            limit=limit,
            offset=offset,
        )
        source_types = await repository.source_types_by_raw_event_ids(
            [event.raw_event_id for event in events if event.raw_event_id is not None]
        )
        return [
            self._to_read_model(
                event,
                source_types.get(event.raw_event_id) if event.raw_event_id is not None else None,
            )
            for event in events
        ]

    def _decrypt_optional_text(
        self, event: BehavioralEvent, column_name: str, value: bytes | None
    ) -> str | None:
        if value is None:
            return None
        return self.encryptor.decrypt_text(
            value,
            AssociatedData(
                table_name="behavioral_events",
                column_name=column_name,
                user_id=str(event.user_id),
                row_id=str(event.id),
            ),
        )

    def _decrypt_optional_json(
        self, event: BehavioralEvent, value: bytes | None
    ) -> dict[str, object] | None:
        text = self._decrypt_optional_text(event, "metadata_encrypted", value)
        if text is None:
            return None
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    def _to_read_model(
        self, event: BehavioralEvent, source_type: SourceType | None
    ) -> BehavioralEventRead:
        return BehavioralEventRead(
            id=event.id,
            raw_event_id=event.raw_event_id,
            event_kind=event.event_kind,
            source_type=source_type,
            started_at=event.started_at,
            ended_at=event.ended_at,
            duration_seconds=event.duration_seconds,
            title=self._decrypt_optional_text(event, "title_encrypted", event.title_encrypted),
            url=self._decrypt_optional_text(event, "url_encrypted", event.url_encrypted),
            domain=event.domain,
            activity_label=event.activity_label,
            topic=event.topic,
            category=event.category,
            productivity_score=event.productivity_score,
            confidence=float(event.confidence) if event.confidence is not None else None,
            classification_method=event.classification_method,
            metadata=self._decrypt_optional_json(event, event.metadata_encrypted),
            created_at=event.created_at,
            updated_at=event.updated_at,
        )
