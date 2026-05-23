from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    ActivityCategory,
    ClassificationMethod,
    EventKind,
    SessionType,
    WindowStatus,
)
from app.models.events import BehavioralEvent
from app.models.sessions import ActivitySession, SessionRebuildWindow
from app.models.user import User
from app.repositories.activity_sessions import ActivitySessionRepository

SESSION_GAP_MINUTES_DEFAULT = 30
SHORT_DISTRACTION_SECONDS_DEFAULT = 5 * 60

_KNOWLEDGE_CATEGORIES = frozenset(
    {
        ActivityCategory.DSA,
        ActivityCategory.DEVELOPMENT,
        ActivityCategory.LEARNING,
        ActivityCategory.STUDY,
    }
)
_SHORT_EMBED_CATEGORIES = frozenset({ActivityCategory.DISTRACTION, ActivityCategory.COMMUNICATION})


class SessionGetProtocol(Protocol):
    async def get(self, model: type[Any], key: Any) -> Any: ...


class ActivitySessionRepositoryProtocol(Protocol):
    async def acquire_rebuild_lock(self, *, user_id: uuid.UUID, local_day: str) -> None: ...

    async def load_events_for_window(
        self, *, user_id: uuid.UUID, started_before: datetime, ended_after: datetime
    ) -> list[BehavioralEvent]: ...

    async def delete_overlapping_sessions(
        self, *, user_id: uuid.UUID, started_before: datetime, ended_after: datetime
    ) -> int: ...

    async def create_session_with_events(
        self, session_row: ActivitySession, event_ids: list[uuid.UUID]
    ) -> ActivitySession: ...


@dataclass(frozen=True)
class RebuildResult:
    window_id: uuid.UUID
    deleted_sessions: int
    created_sessions: int
    loaded_events: int
    padded_start: datetime
    padded_end: datetime


@dataclass
class _EventSlice:
    event: BehavioralEvent
    started_at: datetime
    ended_at: datetime
    duration_seconds: int


@dataclass
class _SessionDraft:
    events: list[_EventSlice] = field(default_factory=list)
    embedded_short_interruptions: int = 0

    @property
    def started_at(self) -> datetime:
        return min(item.started_at for item in self.events)

    @property
    def ended_at(self) -> datetime:
        return max(item.ended_at for item in self.events)

    @property
    def event_ids(self) -> list[uuid.UUID]:
        return [
            item.event.id
            for item in sorted(self.events, key=lambda item: (item.started_at, item.event.id))
        ]

    @property
    def primary_events(self) -> list[_EventSlice]:
        return [item for item in self.events if item.event.category not in _SHORT_EMBED_CATEGORIES]

    @property
    def category(self) -> ActivityCategory:
        candidates = self.primary_events or self.events
        durations: dict[ActivityCategory, int] = {}
        for item in candidates:
            durations[item.event.category] = durations.get(item.event.category, 0) + max(
                item.duration_seconds, 1
            )
        return sorted(durations.items(), key=lambda pair: (-pair[1], pair[0].value))[0][0]

    @property
    def topic(self) -> str | None:
        candidates = self.primary_events or self.events
        durations: dict[str, int] = {}
        for item in candidates:
            if item.event.topic:
                durations[item.event.topic] = durations.get(item.event.topic, 0) + max(
                    item.duration_seconds, 1
                )
        if not durations:
            return None
        return sorted(durations.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]

    @property
    def confidence(self) -> Decimal:
        if not self.events:
            return Decimal("0.500")
        values = [item.event.confidence or Decimal("0.500") for item in self.events]
        confidence = sum(values, Decimal("0.000")) / Decimal(len(values))
        if any(_is_manual_anchor(item.event) for item in self.events):
            confidence = min(confidence + Decimal("0.050"), Decimal("0.980"))
        if any(
            item.event.classification_method is ClassificationMethod.LLM_PENDING
            for item in self.events
        ):
            confidence = min(confidence, Decimal("0.500"))
        if self.embedded_short_interruptions:
            confidence -= Decimal("0.050")
        confidence = max(Decimal("0.000"), min(confidence, Decimal("0.980")))
        return confidence.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


class SessionReconstructionService:
    def __init__(
        self,
        *,
        repository: ActivitySessionRepositoryProtocol | None = None,
        session_gap_minutes: int = SESSION_GAP_MINUTES_DEFAULT,
        short_distraction_seconds: int = SHORT_DISTRACTION_SECONDS_DEFAULT,
    ) -> None:
        self.repository = repository
        self.session_gap = timedelta(minutes=session_gap_minutes)
        self.short_distraction_seconds = short_distraction_seconds

    def _repository(self, session: SessionGetProtocol) -> ActivitySessionRepositoryProtocol:
        return self.repository or ActivitySessionRepository(cast(AsyncSession, session))

    async def rebuild_window(
        self, session: SessionGetProtocol, window: SessionRebuildWindow
    ) -> RebuildResult:
        repository = self._repository(session)
        user = await session.get(User, window.user_id)
        timezone_name = getattr(user, "timezone", None) or "UTC"
        padded_start = _ensure_aware(window.affected_start) - self.session_gap
        padded_end = _ensure_aware(window.affected_end) + self.session_gap

        for local_day in local_days_between(padded_start, padded_end, timezone_name=timezone_name):
            await repository.acquire_rebuild_lock(user_id=window.user_id, local_day=local_day)

        window.status = WindowStatus.PROCESSING
        window.attempt_count = (window.attempt_count or 0) + 1

        events = await repository.load_events_for_window(
            user_id=window.user_id,
            started_before=padded_end,
            ended_after=padded_start,
        )
        event_slices = sorted(
            (_event_slice(event) for event in events),
            key=lambda item: (item.started_at, item.event.id),
        )
        deleted = await repository.delete_overlapping_sessions(
            user_id=window.user_id,
            started_before=padded_end,
            ended_after=padded_start,
        )
        drafts = build_session_drafts(
            event_slices,
            session_gap=self.session_gap,
            short_distraction_seconds=self.short_distraction_seconds,
        )
        created = 0
        for draft in drafts:
            row = _session_row_from_draft(
                draft,
                user_id=window.user_id,
                rebuild_window_start=padded_start,
                rebuild_window_end=padded_end,
            )
            await repository.create_session_with_events(row, draft.event_ids)
            created += 1
        window.status = WindowStatus.COMPLETED
        return RebuildResult(
            window_id=window.id,
            deleted_sessions=deleted,
            created_sessions=created,
            loaded_events=len(event_slices),
            padded_start=padded_start,
            padded_end=padded_end,
        )


def build_session_drafts(
    events: list[_EventSlice], *, session_gap: timedelta, short_distraction_seconds: int
) -> list[_SessionDraft]:
    drafts: list[_SessionDraft] = []
    current: _SessionDraft | None = None
    for item in events:
        if current is None:
            current = _SessionDraft(events=[item])
            continue
        gap = item.started_at - current.ended_at
        short_interrupt = _is_short_embeddable(item, short_distraction_seconds)
        if gap <= session_gap and (
            categories_compatible(current.category, item.event.category) or short_interrupt
        ):
            current.events.append(item)
            if short_interrupt and current.category is not item.event.category:
                current.embedded_short_interruptions += 1
            continue
        drafts.append(current)
        current = _SessionDraft(events=[item])
    if current is not None:
        drafts.append(current)
    return drafts


def categories_compatible(left: ActivityCategory, right: ActivityCategory) -> bool:
    if left == right:
        return True
    if left in _KNOWLEDGE_CATEGORIES and right in _KNOWLEDGE_CATEGORIES:
        return True
    return False


def session_type_for_category(category: ActivityCategory) -> SessionType:
    if category in {ActivityCategory.STUDY, ActivityCategory.LEARNING, ActivityCategory.DSA}:
        return SessionType.STUDY
    if category is ActivityCategory.DEVELOPMENT:
        return SessionType.WORK
    if category is ActivityCategory.FITNESS:
        return SessionType.FITNESS
    if category is ActivityCategory.LIFE_ADMIN:
        return SessionType.LIFE
    if category is ActivityCategory.DISTRACTION:
        return SessionType.DISTRACTION
    if category is ActivityCategory.REST:
        return SessionType.REST
    return SessionType.UNKNOWN


def local_days_between(start: datetime, end: datetime, *, timezone_name: str) -> list[str]:
    timezone = _timezone(timezone_name)
    local_start = start.astimezone(timezone)
    local_end = end.astimezone(timezone)
    day = local_start.date()
    days: list[str] = []
    while day <= local_end.date():
        days.append(day.isoformat())
        day = day + timedelta(days=1)
    return days


def _event_slice(event: BehavioralEvent) -> _EventSlice:
    started_at = _ensure_aware(event.started_at)
    if event.ended_at is not None:
        ended_at = _ensure_aware(event.ended_at)
    elif event.duration_seconds is not None:
        ended_at = started_at + timedelta(seconds=max(event.duration_seconds, 0))
    else:
        ended_at = started_at
    if ended_at < started_at:
        ended_at = started_at
    duration = max(int((ended_at - started_at).total_seconds()), event.duration_seconds or 0, 0)
    return _EventSlice(
        event=event, started_at=started_at, ended_at=ended_at, duration_seconds=duration
    )


def _session_row_from_draft(
    draft: _SessionDraft,
    *,
    user_id: uuid.UUID,
    rebuild_window_start: datetime,
    rebuild_window_end: datetime,
) -> ActivitySession:
    category = draft.category
    duration_seconds = max(int((draft.ended_at - draft.started_at).total_seconds()), 0)
    return ActivitySession(
        user_id=user_id,
        session_type=session_type_for_category(category),
        topic=draft.topic,
        category=category,
        started_at=draft.started_at,
        ended_at=draft.ended_at,
        duration_seconds=duration_seconds,
        confidence=draft.confidence,
        reconstruction_method="deterministic_v1",
        summary=_summary_for_draft(draft),
        rebuild_window_start=rebuild_window_start,
        rebuild_window_end=rebuild_window_end,
        generation=1,
    )


def _summary_for_draft(draft: _SessionDraft) -> str:
    labels: list[str] = []
    for item in draft.events:
        label = (
            item.event.topic
            or item.event.activity_label
            or item.event.domain
            or item.event.category.value
        )
        if label not in labels:
            labels.append(label)
    return ", ".join(labels[:5])


def _is_short_embeddable(item: _EventSlice, threshold_seconds: int) -> bool:
    return (
        item.event.category in _SHORT_EMBED_CATEGORIES
        and item.duration_seconds <= threshold_seconds
    )


def _is_manual_anchor(event: BehavioralEvent) -> bool:
    return event.event_kind in {
        EventKind.MANUAL_ACTIVITY,
        EventKind.GOAL_INPUT,
        EventKind.QUESTION,
        EventKind.REMINDER_RESPONSE,
    }


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value


def _timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")
