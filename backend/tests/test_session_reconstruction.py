from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routes import auth as auth_routes
from app.api.v1.routes import sessions as sessions_routes
from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.models.enums import (
    ActivityCategory,
    ClassificationMethod,
    EventKind,
    RebuildReason,
    SessionType,
    WindowStatus,
)
from app.models.events import BehavioralEvent
from app.models.sessions import ActivitySession, SessionRebuildWindow
from app.services.queue_outbox_service import SESSION_REBUILD_STREAM
from app.services.session_reconstruction import (
    SessionReconstructionService,
    categories_compatible,
)
from app.workers.jobs import JobContext, JobMessage, session_rebuild_foundation_handler


class FakeDbSession:
    def __init__(
        self, user: SimpleNamespace, windows: dict[uuid.UUID, SessionRebuildWindow] | None = None
    ) -> None:
        self.user = user
        self.windows = windows or {}
        self.committed = False

    async def get(self, model: type[Any], key: uuid.UUID | str) -> Any:
        if model.__name__ == "User":
            return self.user
        if model.__name__ == "SessionRebuildWindow":
            return self.windows.get(uuid.UUID(str(key)))
        return None

    async def commit(self) -> None:
        self.committed = True


class FakeSessionRepository:
    def __init__(
        self, events: list[BehavioralEvent], existing_sessions: list[ActivitySession] | None = None
    ) -> None:
        self.events = events
        self.sessions = existing_sessions or []
        self.deleted_ids: list[uuid.UUID] = []
        self.created_links: list[list[uuid.UUID]] = []
        self.locked_days: list[str] = []
        self.delete_calls: list[tuple[datetime, datetime]] = []
        self.load_calls: list[tuple[datetime, datetime]] = []

    async def acquire_rebuild_lock(self, *, user_id: uuid.UUID, local_day: str) -> None:
        del user_id
        self.locked_days.append(local_day)

    async def load_events_for_window(
        self, *, user_id: uuid.UUID, started_before: datetime, ended_after: datetime
    ) -> list[BehavioralEvent]:
        self.load_calls.append((ended_after, started_before))
        return [
            event
            for event in self.events
            if event.user_id == user_id
            and event.started_at < started_before
            and _event_end(event) > ended_after
        ]

    async def delete_overlapping_sessions(
        self, *, user_id: uuid.UUID, started_before: datetime, ended_after: datetime
    ) -> int:
        self.delete_calls.append((ended_after, started_before))
        before = len(self.sessions)
        kept: list[ActivitySession] = []
        for row in self.sessions:
            if (
                row.user_id == user_id
                and row.started_at < started_before
                and row.ended_at > ended_after
            ):
                self.deleted_ids.append(row.id)
            else:
                kept.append(row)
        self.sessions = kept
        return before - len(kept)

    async def create_session_with_events(
        self, session_row: ActivitySession, event_ids: list[uuid.UUID]
    ) -> ActivitySession:
        session_row.id = uuid.uuid4()
        now = datetime(2025, 1, 1, tzinfo=UTC)
        session_row.created_at = now
        session_row.updated_at = now
        self.sessions.append(session_row)
        self.created_links.append(event_ids)
        return session_row


def _event_end(event: BehavioralEvent) -> datetime:
    if event.ended_at is not None:
        return event.ended_at
    return event.started_at + timedelta(seconds=event.duration_seconds or 0)


def _event(
    user_id: uuid.UUID,
    start: datetime,
    minutes: int,
    category: ActivityCategory,
    *,
    topic: str | None = None,
    kind: EventKind = EventKind.BROWSER_ACTIVITY,
    confidence: Decimal | None = None,
    method: ClassificationMethod = ClassificationMethod.RULE,
    domain: str | None = None,
) -> BehavioralEvent:
    return BehavioralEvent(
        id=uuid.uuid4(),
        user_id=user_id,
        raw_event_id=uuid.uuid4(),
        event_kind=kind,
        started_at=start,
        ended_at=start + timedelta(minutes=minutes),
        duration_seconds=minutes * 60,
        domain=domain,
        activity_label=topic or domain,
        topic=topic,
        category=category,
        productivity_score=80,
        confidence=confidence or Decimal("0.950"),
        classification_method=method,
    )


def _window(
    user_id: uuid.UUID,
    start: datetime,
    end: datetime,
    reason: RebuildReason = RebuildReason.NEW_EVENT,
) -> SessionRebuildWindow:
    return SessionRebuildWindow(
        id=uuid.uuid4(),
        user_id=user_id,
        affected_start=start,
        affected_end=end,
        reason=reason,
        status=WindowStatus.PENDING,
        attempt_count=0,
    )


def _existing_session(user_id: uuid.UUID, start: datetime, end: datetime) -> ActivitySession:
    now = datetime(2025, 1, 1, tzinfo=UTC)
    return ActivitySession(
        id=uuid.uuid4(),
        user_id=user_id,
        session_type=SessionType.STUDY,
        category=ActivityCategory.LEARNING,
        topic="react",
        started_at=start,
        ended_at=end,
        duration_seconds=int((end - start).total_seconds()),
        confidence=Decimal("0.950"),
        reconstruction_method="old",
        summary="old",
        generation=1,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio()
async def test_react_study_session_groups_compatible_sources_and_short_distraction() -> None:
    user_id = uuid.uuid4()
    base = datetime(2025, 6, 1, 9, 0, tzinfo=UTC)
    events = [
        _event(user_id, base, 20, ActivityCategory.LEARNING, topic="react", domain="udemy.com"),
        _event(
            user_id,
            base + timedelta(minutes=22),
            15,
            ActivityCategory.STUDY,
            topic="react",
            domain="react.dev",
        ),
        _event(
            user_id,
            base + timedelta(minutes=40),
            10,
            ActivityCategory.DEVELOPMENT,
            topic="react",
            domain="stackoverflow.com",
        ),
        _event(
            user_id,
            base + timedelta(minutes=52),
            3,
            ActivityCategory.DISTRACTION,
            topic="shorts",
            domain="youtube.com",
        ),
        _event(
            user_id,
            base + timedelta(minutes=58),
            15,
            ActivityCategory.DEVELOPMENT,
            topic="react",
            domain="github.com",
        ),
    ]
    repo = FakeSessionRepository(events)
    window = _window(user_id, base, base + timedelta(hours=2))

    result = await SessionReconstructionService(repository=repo).rebuild_window(
        FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC")),
        window,
    )

    assert result.created_sessions == 1
    assert repo.locked_days == ["2025-06-01"]
    session = repo.sessions[0]
    assert session.started_at == base
    assert session.ended_at == base + timedelta(minutes=73)
    assert session.category in {
        ActivityCategory.DEVELOPMENT,
        ActivityCategory.LEARNING,
        ActivityCategory.STUDY,
    }
    assert session.topic == "react"
    assert session.confidence == Decimal("0.900")
    assert repo.created_links == [[event.id for event in events]]


@pytest.mark.asyncio()
async def test_midnight_crossing_overlapping_session_is_replaced_with_boundary_padding() -> None:
    user_id = uuid.uuid4()
    day = datetime(2025, 6, 2, 0, 0, tzinfo=UTC)
    old = _existing_session(user_id, day - timedelta(minutes=20), day + timedelta(minutes=40))
    events = [
        _event(user_id, day - timedelta(minutes=20), 35, ActivityCategory.LEARNING, topic="ml"),
        _event(user_id, day + timedelta(minutes=20), 20, ActivityCategory.STUDY, topic="ml"),
    ]
    repo = FakeSessionRepository(events, [old])
    window = _window(user_id, day, day + timedelta(hours=1), RebuildReason.LATE_EVENT)

    await SessionReconstructionService(repository=repo).rebuild_window(
        FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC")),
        window,
    )

    assert repo.locked_days == ["2025-06-01", "2025-06-02"]
    assert repo.deleted_ids == [old.id]
    assert len(repo.sessions) == 1
    assert repo.sessions[0].started_at == day - timedelta(minutes=20)
    assert repo.sessions[0].ended_at == day + timedelta(minutes=40)
    assert repo.delete_calls[0] == (
        day - timedelta(minutes=30),
        day + timedelta(hours=1, minutes=30),
    )


@pytest.mark.asyncio()
async def test_late_event_near_rebuild_edge_changes_prior_session() -> None:
    user_id = uuid.uuid4()
    base = datetime(2025, 6, 1, 9, 0, tzinfo=UTC)
    old = _existing_session(user_id, base, base + timedelta(minutes=20))
    events = [
        _event(user_id, base, 20, ActivityCategory.LEARNING, topic="backend"),
        _event(
            user_id, base + timedelta(minutes=45), 20, ActivityCategory.DEVELOPMENT, topic="backend"
        ),
    ]
    repo = FakeSessionRepository(events, [old])
    window = _window(
        user_id,
        base + timedelta(minutes=45),
        base + timedelta(minutes=65),
        RebuildReason.LATE_EVENT,
    )

    await SessionReconstructionService(repository=repo).rebuild_window(
        FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC")),
        window,
    )

    assert old.id in repo.deleted_ids
    assert len(repo.sessions) == 1
    assert repo.sessions[0].started_at == base
    assert repo.sessions[0].ended_at == base + timedelta(minutes=65)


@pytest.mark.asyncio()
async def test_historical_import_and_backdated_manual_update_first_last_sessions() -> None:
    user_id = uuid.uuid4()
    day = datetime(2025, 5, 20, 0, 0, tzinfo=UTC)
    existing = _existing_session(user_id, day + timedelta(hours=10), day + timedelta(hours=11))
    events = [
        _event(
            user_id,
            day + timedelta(hours=8),
            30,
            ActivityCategory.LEARNING,
            topic="dsa",
            confidence=Decimal("0.650"),
        ),
        _event(
            user_id,
            day + timedelta(hours=10),
            60,
            ActivityCategory.DSA,
            topic="dsa",
            confidence=Decimal("0.950"),
        ),
        _event(
            user_id,
            day + timedelta(hours=11, minutes=20),
            25,
            ActivityCategory.DSA,
            topic="dsa",
            kind=EventKind.MANUAL_ACTIVITY,
            confidence=Decimal("0.930"),
        ),
    ]
    repo = FakeSessionRepository(events, [existing])
    window = _window(user_id, day, day + timedelta(days=1), RebuildReason.IMPORT_BACKFILL)

    await SessionReconstructionService(repository=repo).rebuild_window(
        FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC")),
        window,
    )

    assert existing.id in repo.deleted_ids
    assert len(repo.sessions) == 2
    assert repo.sessions[0].started_at == day + timedelta(hours=8)
    assert repo.sessions[1].started_at == day + timedelta(hours=10)
    assert repo.sessions[1].ended_at == day + timedelta(hours=11, minutes=45)
    assert repo.sessions[1].confidence == Decimal("0.980")


@pytest.mark.asyncio()
async def test_long_youtube_shorts_creates_distraction_session_but_short_one_embeds() -> None:
    user_id = uuid.uuid4()
    base = datetime(2025, 6, 1, 12, 0, tzinfo=UTC)
    events = [
        _event(user_id, base, 25, ActivityCategory.LEARNING, topic="ml"),
        _event(
            user_id, base + timedelta(minutes=26), 4, ActivityCategory.DISTRACTION, topic="shorts"
        ),
        _event(
            user_id, base + timedelta(minutes=35), 20, ActivityCategory.DISTRACTION, topic="shorts"
        ),
    ]
    repo = FakeSessionRepository(events)
    window = _window(user_id, base, base + timedelta(hours=1))

    await SessionReconstructionService(repository=repo).rebuild_window(
        FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC")),
        window,
    )

    assert [row.category for row in repo.sessions] == [
        ActivityCategory.LEARNING,
        ActivityCategory.DISTRACTION,
    ]
    assert repo.sessions[0].ended_at == base + timedelta(minutes=30)
    assert repo.sessions[0].confidence == Decimal("0.900")


@pytest.mark.asyncio()
async def test_rerunning_same_rebuild_is_idempotent() -> None:
    user_id = uuid.uuid4()
    base = datetime(2025, 6, 1, 9, 0, tzinfo=UTC)
    events = [
        _event(user_id, base, 20, ActivityCategory.LEARNING, topic="react"),
        _event(user_id, base + timedelta(minutes=25), 20, ActivityCategory.STUDY, topic="react"),
    ]
    repo = FakeSessionRepository(events)
    window = _window(user_id, base, base + timedelta(hours=1))
    service = SessionReconstructionService(repository=repo)
    fake_session = FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC"))

    await service.rebuild_window(fake_session, window)
    first_signature = [
        (row.started_at, row.ended_at, row.category, row.topic) for row in repo.sessions
    ]
    window.status = WindowStatus.PENDING
    await service.rebuild_window(fake_session, window)
    second_signature = [
        (row.started_at, row.ended_at, row.category, row.topic) for row in repo.sessions
    ]

    assert first_signature == second_signature
    assert len(repo.sessions) == 1


@pytest.mark.asyncio()
async def test_worker_handler_uses_reconstruction_service_and_completes_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid.uuid4()
    window = _window(user_id, datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 6, 2, tzinfo=UTC))
    calls: list[uuid.UUID] = []

    class FakeService:
        def __init__(self, **kwargs: Any) -> None:
            assert kwargs["session_gap_minutes"] == Settings().session_gap_minutes

        async def rebuild_window(self, session: Any, passed_window: SessionRebuildWindow) -> None:
            del session
            calls.append(passed_window.id)
            passed_window.status = WindowStatus.COMPLETED

    monkeypatch.setattr("app.workers.jobs.SessionReconstructionService", FakeService)
    context = JobContext(
        session=cast(
            Any,
            FakeDbSession(SimpleNamespace(id=user_id, timezone="UTC"), {window.id: window}),
        ),
        message=JobMessage(
            stream_name=SESSION_REBUILD_STREAM,
            message_id="1-0",
            outbox_id=None,
            dedupe_key=f"session-rebuild:{window.id}",
            payload={"session_rebuild_window_id": str(window.id)},
        ),
    )

    await session_rebuild_foundation_handler(context)

    assert calls == [window.id]
    assert window.status is WindowStatus.COMPLETED


def test_category_compatibility_matrix_core_cases() -> None:
    assert categories_compatible(ActivityCategory.LEARNING, ActivityCategory.STUDY)
    assert categories_compatible(ActivityCategory.DEVELOPMENT, ActivityCategory.LEARNING)
    assert categories_compatible(ActivityCategory.DSA, ActivityCategory.STUDY)
    assert not categories_compatible(ActivityCategory.FITNESS, ActivityCategory.LEARNING)
    assert not categories_compatible(ActivityCategory.REST, ActivityCategory.LIFE_ADMIN)


def test_session_list_endpoint_is_registered_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(trusted_hosts=["*"], cors_origins=["http://localhost:3000"])
    app = create_app(settings)
    user = SimpleNamespace(id=uuid.uuid4(), is_active=True)
    now = datetime(2025, 6, 1, 9, 0, tzinfo=UTC)
    row = _existing_session(user.id, now, now + timedelta(hours=1))
    calls: list[dict[str, Any]] = []

    class FakeRepo:
        def __init__(self, session: Any) -> None:
            del session

        async def list_for_user(self, **kwargs: Any) -> list[ActivitySession]:
            calls.append(kwargs)
            return [row]

    async def fake_db() -> Any:
        yield SimpleNamespace()

    monkeypatch.setattr(sessions_routes, "ActivitySessionRepository", FakeRepo)
    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[auth_routes.get_current_user] = lambda: user

    response = TestClient(app).get(
        "/api/v1/sessions?category=learning&topic=react&limit=10",
        headers={"Authorization": "Bearer test"},
    )

    assert response.status_code == 200
    assert response.json()[0]["category"] == "learning"
    assert calls[0]["user_id"] == user.id
    assert calls[0]["category"] is ActivityCategory.LEARNING
    assert calls[0]["topic"] == "react"
    assert calls[0]["limit"] == 10
