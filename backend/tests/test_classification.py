from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.encryption import AssociatedData, FieldEncryptionConfig, FieldEncryptor
from app.models.enums import (
    ActivityCategory,
    ClassificationMethod,
    EventKind,
    GoalType,
    PrivacyLevel,
    ProcessingStatus,
    QueueOutboxStatus,
    RebuildReason,
    SourceType,
    WindowStatus,
)
from app.models.events import RawEvent
from app.models.queue import QueueOutbox
from app.models.sessions import SessionRebuildWindow
from app.services.classification_service import ClassificationInput, ClassificationService
from app.services.normalization_service import RawEventNormalizationService
from app.services.parsing_service import EnglishParsingService, parse_english_datetime


@pytest.fixture()
def encryptor() -> FieldEncryptor:
    key = base64.b64encode(b"n" * 32).decode("ascii")
    return FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="test", keys={"test": key})
    )


def _base_time() -> datetime:
    return datetime(2025, 6, 1, 10, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "kind", "topic"),
    [
        ("started studying ml", EventKind.MANUAL_ACTIVITY, "ml"),
        ("going to gym", EventKind.MANUAL_ACTIVITY, "gym"),
        ("finished dinner", EventKind.MANUAL_ACTIVITY, "dinner"),
        ("working on client project", EventKind.MANUAL_ACTIVITY, "client project"),
        ("sleeping now", EventKind.MANUAL_ACTIVITY, "sleep"),
        ("what should i study today?", EventKind.QUESTION, None),
        ("show productivity today", EventKind.QUESTION, None),
        ("what topics am i neglecting?", EventKind.QUESTION, None),
    ],
)
def test_required_activity_and_question_fixtures_parse(
    text: str, kind: EventKind, topic: str | None
) -> None:
    parsed = EnglishParsingService().parse_message(
        text, occurred_at=_base_time(), timezone_name="Asia/Kolkata"
    )

    assert parsed.kind is kind
    assert parsed.topic == topic
    assert parsed.confidence == 0.9


@pytest.mark.parametrize(
    ("text", "goal_type", "topic", "month", "day"),
    [
        ("learn backend by july", GoalType.LEARNING, "backend", 7, 1),
        ("exam on june 28 dbms", GoalType.EXAM, "dbms", 6, 28),
        ("client deadline may 24", GoalType.CLIENT_DEADLINE, "client", 5, 24),
    ],
)
def test_required_goal_fixtures_parse_dates_in_user_timezone(
    text: str, goal_type: GoalType, topic: str, month: int, day: int
) -> None:
    parsed = EnglishParsingService().parse_message(
        text,
        occurred_at=datetime(2025, 1, 15, 12, tzinfo=UTC),
        timezone_name="Asia/Kolkata",
    )

    assert parsed.kind is EventKind.GOAL_INPUT
    assert parsed.goal is not None
    assert parsed.goal.goal_type is goal_type
    assert parsed.goal.topic == topic
    assert parsed.goal.target_date is not None
    assert parsed.goal.target_date.month == month
    assert parsed.goal.target_date.day == day
    assert parsed.goal.target_date.tzinfo is not None


def test_dateparser_resolves_relative_english_dates() -> None:
    parsed = parse_english_datetime(
        "in 2 days",
        base=datetime(2025, 6, 1, 9, 0, tzinfo=UTC),
        timezone_name="Asia/Kolkata",
        prefer_future=True,
    )

    assert parsed is not None
    assert parsed.date() == date(2025, 6, 3)


@pytest.mark.asyncio()
async def test_deterministic_classification_examples_and_chatgpt_enum() -> None:
    service = ClassificationService()

    github = await service.classify(
        ClassificationInput(
            source_type=SourceType.CHROME_EXTENSION,
            domain="github.com",
            url="https://github.com/org/repo",
            title="Pull request",
        )
    )
    shorts = await service.classify(
        ClassificationInput(
            source_type=SourceType.CHROME_EXTENSION,
            domain="youtube.com",
            url="https://youtube.com/shorts/abc",
            title="Shorts",
        )
    )
    chatgpt = await service.classify(
        ClassificationInput(
            source_type=SourceType.CHROME_EXTENSION,
            domain="chatgpt.com",
            url="https://chatgpt.com/c/1",
            title="ChatGPT",
        )
    )

    assert github.category is ActivityCategory.DEVELOPMENT
    assert github.method is ClassificationMethod.RULE
    assert shorts.category is ActivityCategory.DISTRACTION
    assert chatgpt.category is ActivityCategory.LEARNING
    assert chatgpt.topic == "ai"


@pytest.mark.asyncio()
async def test_ambiguous_messages_are_llm_pending() -> None:
    classification = await ClassificationService().classify(
        ClassificationInput(
            source_type=SourceType.MANUAL, activity_label="random unstructured note"
        )
    )

    assert classification.category is ActivityCategory.UNKNOWN
    assert classification.method is ClassificationMethod.LLM_PENDING
    assert classification.confidence == Decimal("0.500")


class _FakeSession:
    def __init__(self, user: SimpleNamespace) -> None:
        self.user = user
        self.added: list[Any] = []

    async def get(self, model: type[Any], key: uuid.UUID) -> Any:
        del model, key
        return self.user

    def add(self, value: Any) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        return None


class _FakeQueue:
    def __init__(self) -> None:
        self.session_rebuild_ids: list[uuid.UUID] = []

    async def enqueue_session_rebuild(
        self, session: _FakeSession, window_id: uuid.UUID
    ) -> QueueOutbox:
        del session
        self.session_rebuild_ids.append(window_id)
        return QueueOutbox(
            stream_name="session-rebuild",
            dedupe_key=f"session-rebuild:{window_id}",
            payload={"session_rebuild_window_id": str(window_id)},
            status=QueueOutboxStatus.PENDING,
            available_at=datetime.now(UTC),
        )


def _encrypted_raw(
    encryptor: FieldEncryptor, user_id: uuid.UUID, payload: dict[str, Any]
) -> RawEvent:
    raw_id = uuid.uuid4()
    encrypted = encryptor.encrypt(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        AssociatedData(
            table_name="raw_events",
            column_name="payload_encrypted",
            user_id=str(user_id),
            row_id=str(raw_id),
        ),
    )
    return RawEvent(
        id=raw_id,
        user_id=user_id,
        source_id=uuid.uuid4(),
        source_type=SourceType.MANUAL,
        external_event_id="manual-1",
        event_type="manual_activity_log",
        occurred_at=datetime(2025, 1, 15, 10, tzinfo=UTC),
        received_at=datetime(2025, 1, 15, 10, 1, tzinfo=UTC),
        payload_encrypted=encrypted,
        payload_sha256="x" * 64,
        confidence=Decimal("0.900"),
        privacy_level=PrivacyLevel.MANUAL_USER_TEXT,
        processing_status=ProcessingStatus.PENDING,
    )


@pytest.mark.asyncio()
async def test_normalization_decrypts_in_service_and_enqueues_rebuild_window(
    encryptor: FieldEncryptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.normalization_service as normalization_module

    class FakeBehaviorRepo:
        def __init__(self, session: _FakeSession) -> None:
            self.session = session

        async def upsert_for_raw_event(self, event: Any) -> tuple[Any, bool]:
            self.session.add(event)
            return event, True

    class FakeGoalRepo:
        def __init__(self, session: _FakeSession) -> None:
            self.session = session

        async def upsert_for_source_event(self, goal: Any) -> tuple[Any, bool]:
            self.session.add(goal)
            return goal, True

    class FakeWindowRepo:
        def __init__(self, session: _FakeSession) -> None:
            self.session = session

        async def create_pending(self, **kwargs: Any) -> tuple[SessionRebuildWindow, bool]:
            window = SessionRebuildWindow(
                id=uuid.uuid4(), status=WindowStatus.PENDING, attempt_count=0, **kwargs
            )
            self.session.add(window)
            return window, True

    monkeypatch.setattr(normalization_module, "BehavioralEventWriteRepository", FakeBehaviorRepo)
    monkeypatch.setattr(normalization_module, "GoalRepository", FakeGoalRepo)
    monkeypatch.setattr(normalization_module, "SessionRebuildWindowRepository", FakeWindowRepo)

    user_id = uuid.uuid4()
    session = _FakeSession(SimpleNamespace(id=user_id, timezone="Asia/Kolkata"))
    queue = _FakeQueue()
    raw = _encrypted_raw(encryptor, user_id, {"text": "learn backend by july"})

    result = await RawEventNormalizationService(
        encryptor=encryptor,
        queue_outbox=queue,  # type: ignore[arg-type]
    ).normalize_raw_event(session, raw)  # type: ignore[arg-type]

    assert result.behavioral_event is not None
    assert result.behavioral_event.event_kind is EventKind.GOAL_INPUT
    assert result.behavioral_event.classification_method is ClassificationMethod.RULE
    assert result.goal is not None
    assert result.goal.topic == "backend"
    assert result.goal.target_date is not None and result.goal.target_date.month == 7
    assert queue.session_rebuild_ids == [result.enqueued_rebuild_window_id]
    assert any(isinstance(row, SessionRebuildWindow) for row in session.added)

    title = encryptor.decrypt_text(
        result.behavioral_event.title_encrypted,
        AssociatedData(
            table_name="behavioral_events",
            column_name="title_encrypted",
            user_id=str(user_id),
            row_id=str(result.behavioral_event.id),
        ),
    )
    assert title == "learn backend by july"


def test_rebuild_reason_for_imports_is_import_backfill(encryptor: FieldEncryptor) -> None:
    from app.services.normalization_service import rebuild_reason_for

    raw = _encrypted_raw(encryptor, uuid.uuid4(), {"text": "started studying ml"})
    raw.source_type = SourceType.GOOGLE_HISTORY
    raw.privacy_level = PrivacyLevel.IMPORT_HISTORY
    raw.received_at = raw.occurred_at + timedelta(days=10)

    assert rebuild_reason_for(raw) is RebuildReason.IMPORT_BACKFILL
