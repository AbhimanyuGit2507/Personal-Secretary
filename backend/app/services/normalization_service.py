from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import AssociatedData, FieldEncryptor
from app.models.enums import (
    ActivityCategory,
    ClassificationMethod,
    EventKind,
    GoalStatus,
    GoalType,
    PrivacyLevel,
    RebuildReason,
    SourceType,
)
from app.models.events import BehavioralEvent, RawEvent
from app.models.goals import Goal
from app.models.user import User
from app.repositories.behavioral_events import BehavioralEventWriteRepository
from app.repositories.classification_rules import ClassificationRuleRepository
from app.repositories.goals import GoalRepository
from app.repositories.session_rebuild_windows import SessionRebuildWindowRepository
from app.services.classification_service import ClassificationInput, ClassificationService
from app.services.parsing_service import EnglishParsingService, ParsedMessage
from app.services.queue_outbox_service import QueueOutboxService

DEFAULT_SESSION_GAP_MINUTES = 30


@dataclass(frozen=True)
class NormalizationResult:
    behavioral_event: BehavioralEvent | None
    created_event: bool
    goal: Goal | None = None
    created_goal: bool = False
    enqueued_rebuild_window_id: uuid.UUID | None = None


class RawEventNormalizationService:
    def __init__(
        self,
        *,
        encryptor: FieldEncryptor,
        parser: EnglishParsingService | None = None,
        classifier: ClassificationService | None = None,
        queue_outbox: QueueOutboxService | None = None,
        session_gap_minutes: int = DEFAULT_SESSION_GAP_MINUTES,
    ) -> None:
        self.encryptor = encryptor
        self.parser = parser or EnglishParsingService()
        self.classifier = classifier
        self.queue_outbox = queue_outbox or QueueOutboxService()
        self.session_gap_minutes = session_gap_minutes

    async def normalize_raw_event(
        self, session: AsyncSession, raw_event: RawEvent
    ) -> NormalizationResult:
        payload = self._decrypt_raw_payload(raw_event)
        user = await session.get(User, raw_event.user_id)
        timezone_name = getattr(user, "timezone", None) or "UTC"
        normalized = await self._normalize_payload(raw_event, payload, timezone_name=timezone_name)
        event = self._behavioral_event(raw_event, normalized)
        behavior_repo = BehavioralEventWriteRepository(session)
        event, created_event = await behavior_repo.upsert_for_raw_event(event)

        goal: Goal | None = None
        created_goal = False
        if normalized.parsed.goal is not None:
            goal = self._goal_from_parsed(event, normalized)
            goal, created_goal = await GoalRepository(session).upsert_for_source_event(goal)

        window_id = None
        if created_event or created_goal:
            window, _ = await SessionRebuildWindowRepository(session).create_pending(
                user_id=raw_event.user_id,
                affected_start=affected_window_start(
                    event.started_at, timezone_name, self.session_gap_minutes
                ),
                affected_end=affected_window_end(
                    event.ended_at or event.started_at, timezone_name, self.session_gap_minutes
                ),
                reason=rebuild_reason_for(raw_event),
            )
            await self.queue_outbox.enqueue_session_rebuild(session, window.id)
            window_id = window.id
        return NormalizationResult(
            behavioral_event=event,
            created_event=created_event,
            goal=goal,
            created_goal=created_goal,
            enqueued_rebuild_window_id=window_id,
        )

    def _decrypt_raw_payload(self, raw_event: RawEvent) -> dict[str, Any]:
        text = self.encryptor.decrypt_text(
            raw_event.payload_encrypted,
            AssociatedData(
                table_name="raw_events",
                column_name="payload_encrypted",
                user_id=str(raw_event.user_id),
                row_id=str(raw_event.id),
            ),
        )
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("raw event payload must be a JSON object")
        return parsed

    async def _normalize_payload(
        self, raw_event: RawEvent, payload: dict[str, Any], *, timezone_name: str
    ) -> _NormalizedPayload:
        source_input = self._normalization_input(raw_event, payload, timezone_name=timezone_name)

        classifier_service = self.classifier or ClassificationService()
        classification = await classifier_service.classify(
            ClassificationInput(
                source_type=raw_event.source_type,
                domain=source_input.domain,
                url=source_input.url,
                title=source_input.title,
                activity_label=source_input.activity_label,
                topic=source_input.topic,
            )
        )
        if (
            source_input.parsed.kind in {EventKind.QUESTION, EventKind.GOAL_INPUT}
            and classification.method is ClassificationMethod.LLM_PENDING
        ):
            method = ClassificationMethod.RULE
            category = classification.category
            confidence = Decimal("0.900")
        else:
            method = classification.method
            category = classification.category
            confidence = classification.confidence
        return _NormalizedPayload(
            event_kind=source_input.event_kind,
            title=source_input.title,
            url=source_input.url,
            domain=source_input.domain,
            activity_label=source_input.activity_label,
            topic=classification.topic or source_input.topic,
            category=category,
            productivity_score=classification.productivity_score,
            confidence=confidence,
            classification_method=method,
            parsed=source_input.parsed,
            payload=payload,
        )

    def _normalization_input(
        self, raw_event: RawEvent, payload: dict[str, Any], *, timezone_name: str
    ) -> _NormalizationInput:
        if raw_event.source_type is SourceType.CHROME_EXTENSION:
            return _browser_normalization_input(payload)
        if raw_event.source_type is SourceType.GOOGLE_HISTORY:
            return _google_history_normalization_input(payload)
        return _manual_text_normalization_input(
            raw_event, payload, parser=self.parser, timezone_name=timezone_name
        )

    def _behavioral_event(
        self, raw_event: RawEvent, normalized: _NormalizedPayload
    ) -> BehavioralEvent:
        event_id = uuid.uuid4()
        started_at = (
            _payload_datetime(normalized.payload.get("started_at")) or raw_event.occurred_at
        )
        ended_at = _payload_datetime(normalized.payload.get("ended_at"))
        duration = normalized.payload.get("duration_seconds")
        duration_seconds = int(duration) if isinstance(duration, int | float) else None
        return BehavioralEvent(
            id=event_id,
            user_id=raw_event.user_id,
            raw_event_id=raw_event.id,
            event_kind=normalized.event_kind,
            started_at=started_at,
            ended_at=ended_at,
            duration_seconds=duration_seconds,
            title_encrypted=self._encrypt_optional(
                normalized.title,
                table_name="behavioral_events",
                column_name="title_encrypted",
                user_id=raw_event.user_id,
                row_id=event_id,
            ),
            url_encrypted=self._encrypt_optional(
                normalized.url,
                table_name="behavioral_events",
                column_name="url_encrypted",
                user_id=raw_event.user_id,
                row_id=event_id,
            ),
            domain=normalized.domain,
            activity_label=normalized.activity_label,
            topic=normalized.topic,
            category=normalized.category,
            productivity_score=normalized.productivity_score,
            confidence=normalized.confidence,
            classification_method=normalized.classification_method,
            metadata_encrypted=self.encryptor.encrypt(
                json.dumps(
                    normalized.payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ),
                AssociatedData(
                    table_name="behavioral_events",
                    column_name="metadata_encrypted",
                    user_id=str(raw_event.user_id),
                    row_id=str(event_id),
                ),
            ),
        )

    def _goal_from_parsed(self, event: BehavioralEvent, normalized: _NormalizedPayload) -> Goal:
        assert normalized.parsed.goal is not None
        parsed_goal = normalized.parsed.goal
        goal_id = uuid.uuid4()
        return Goal(
            id=goal_id,
            user_id=event.user_id,
            source_event_id=event.id,
            title=parsed_goal.title[:255],
            description_encrypted=self._encrypt_optional(
                normalized.title,
                table_name="goals",
                column_name="description_encrypted",
                user_id=event.user_id,
                row_id=goal_id,
            ),
            topic=parsed_goal.topic,
            goal_type=parsed_goal.goal_type or GoalType.PROJECT,
            target_date=parsed_goal.target_date.date() if parsed_goal.target_date else None,
            status=GoalStatus.ACTIVE,
            priority=parsed_goal.priority,
            parsed_from_text_encrypted=self._encrypt_optional(
                normalized.title,
                table_name="goals",
                column_name="parsed_from_text_encrypted",
                user_id=event.user_id,
                row_id=goal_id,
            ),
        )

    def _encrypt_optional(
        self,
        value: str | None,
        *,
        table_name: str,
        column_name: str,
        user_id: uuid.UUID,
        row_id: uuid.UUID | None = None,
    ) -> bytes | None:
        if value is None:
            return None
        return self.encryptor.encrypt(
            value,
            AssociatedData(
                table_name=table_name,
                column_name=column_name,
                user_id=str(user_id),
                row_id=str(row_id) if row_id else None,
            ),
        )


@dataclass(frozen=True)
class _NormalizedPayload:
    event_kind: EventKind
    title: str | None
    url: str | None
    domain: str | None
    activity_label: str | None
    topic: str | None
    category: ActivityCategory
    productivity_score: int | None
    confidence: Decimal
    classification_method: ClassificationMethod
    parsed: ParsedMessage
    payload: dict[str, Any]


@dataclass(frozen=True)
class _NormalizationInput:
    parsed: ParsedMessage
    event_kind: EventKind
    title: str | None
    url: str | None
    domain: str | None
    activity_label: str | None
    topic: str | None


def make_normalization_service(
    encryptor: FieldEncryptor, session: AsyncSession
) -> RawEventNormalizationService:
    return RawEventNormalizationService(
        encryptor=encryptor,
        classifier=ClassificationService(rules=ClassificationRuleRepository(session)),
    )


def affected_window_start(started_at: datetime, timezone_name: str, gap_minutes: int) -> datetime:
    timezone, local = _local_datetime(started_at, timezone_name)
    day_start = datetime.combine(local.date(), time.min, tzinfo=timezone)
    return (day_start - timedelta(minutes=gap_minutes)).astimezone(UTC)


def affected_window_end(ended_at: datetime, timezone_name: str, gap_minutes: int) -> datetime:
    timezone, local = _local_datetime(ended_at, timezone_name)
    day_end = datetime.combine(local.date(), time.max, tzinfo=timezone)
    return (day_end + timedelta(minutes=gap_minutes)).astimezone(UTC)


def rebuild_reason_for(raw_event: RawEvent) -> RebuildReason:
    if (
        raw_event.source_type is SourceType.GOOGLE_HISTORY
        or raw_event.privacy_level is PrivacyLevel.IMPORT_HISTORY
    ):
        return RebuildReason.IMPORT_BACKFILL
    if (
        raw_event.source_type is SourceType.MANUAL
        and raw_event.occurred_at < raw_event.received_at - timedelta(minutes=5)
    ):
        return RebuildReason.MANUAL_BACKFILL
    if raw_event.occurred_at < raw_event.received_at - timedelta(hours=1):
        return RebuildReason.LATE_EVENT
    return RebuildReason.NEW_EVENT


def _manual_text(raw_event: RawEvent, payload: dict[str, Any]) -> str | None:
    if raw_event.source_type is SourceType.WHATSAPP:
        return _optional_str(payload.get("body"))
    return _optional_str(payload.get("text"))


def _browser_normalization_input(payload: dict[str, Any]) -> _NormalizationInput:
    title = _optional_str(payload.get("title"))
    url = _optional_str(payload.get("url"))
    return _NormalizationInput(
        parsed=ParsedMessage(kind=EventKind.BROWSER_ACTIVITY, confidence=0.95),
        event_kind=EventKind.BROWSER_ACTIVITY,
        title=title,
        url=url,
        domain=_optional_str(payload.get("domain")),
        activity_label=title,
        topic=None,
    )


def _google_history_normalization_input(payload: dict[str, Any]) -> _NormalizationInput:
    title = _optional_str(payload.get("title"))
    url = _optional_str(payload.get("url"))
    return _NormalizationInput(
        parsed=ParsedMessage(kind=EventKind.GOOGLE_HISTORY_ITEM, confidence=0.65),
        event_kind=EventKind.GOOGLE_HISTORY_ITEM,
        title=title,
        url=url,
        domain=_domain_from_url(url),
        activity_label=title,
        topic=None,
    )


def _manual_text_normalization_input(
    raw_event: RawEvent,
    payload: dict[str, Any],
    *,
    parser: EnglishParsingService,
    timezone_name: str,
) -> _NormalizationInput:
    text = _manual_text(raw_event, payload)
    parsed = parser.parse_message(
        text or "", occurred_at=raw_event.occurred_at, timezone_name=timezone_name
    )
    return _NormalizationInput(
        parsed=parsed,
        event_kind=parsed.kind or EventKind.MANUAL_ACTIVITY,
        title=text,
        url=None,
        domain=None,
        activity_label=parsed.activity_label or (text if parsed.kind is None else None),
        topic=parsed.topic,
    )


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _payload_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _domain_from_url(url: str | None) -> str | None:
    if not url or "://" not in url:
        return None
    host = url.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].casefold()
    return host[4:] if host.startswith("www.") else host


def _timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _local_datetime(value: datetime, timezone_name: str) -> tuple[ZoneInfo, datetime]:
    timezone = _timezone(timezone_name)
    local = value.astimezone(timezone) if value.tzinfo else value.replace(tzinfo=timezone)
    return timezone, local
