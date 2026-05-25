from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routes import auth as auth_routes
from app.api.v1.routes import events as events_routes
from app.core.config import Settings, get_settings
from app.core.encryption import AssociatedData, FieldEncryptionConfig, FieldEncryptor
from app.db.session import get_db_session
from app.main import create_app
from app.models.enums import PrivacyLevel, SourceType
from app.schemas.events import BrowserEventInput, ManualEventRequest
from app.services.ingestion_service import (
    IngestionService,
    IngestionValidationError,
    canonicalize_browser_url,
)
from tests.fakes.session import FakeSession


class FakeRawEventRepository:
    def __init__(self) -> None:
        self.rows_by_key: dict[tuple[uuid.UUID, str], SimpleNamespace] = {}
        self.rows: list[SimpleNamespace] = []
        self.calls: list[dict[str, Any]] = []

    async def create_idempotent(self, **kwargs: Any) -> tuple[SimpleNamespace, bool]:
        self.calls.append(kwargs)
        external_event_id = kwargs["external_event_id"]
        key = (kwargs["source_id"], external_event_id) if external_event_id is not None else None
        if key is not None and key in self.rows_by_key:
            return self.rows_by_key[key], False
        row = SimpleNamespace(
            id=kwargs["raw_event_id"],
            user_id=kwargs["user_id"],
            source_id=kwargs["source_id"],
            source_type=kwargs["source_type"],
            external_event_id=external_event_id,
            event_type=kwargs["event_type"],
            occurred_at=kwargs["occurred_at"],
            payload_encrypted=kwargs["payload_encrypted"],
            payload_sha256=kwargs["payload_sha256"],
            privacy_level=kwargs["privacy_level"],
            confidence=kwargs["confidence"],
        )
        self.rows.append(row)
        if key is not None:
            self.rows_by_key[key] = row
        return row, True


class FakeSourceRepository:
    def __init__(self, source: SimpleNamespace) -> None:
        self.source = source

    async def get_or_create_manual_source(self, *, user_id: uuid.UUID) -> SimpleNamespace:
        assert user_id == self.source.user_id
        return self.source


class FakeQueueOutboxService:
    def __init__(self) -> None:
        self.enqueued_raw_event_ids: list[uuid.UUID] = []

    async def enqueue_raw_event(
        self, session: FakeSession, raw_event_id: uuid.UUID
    ) -> SimpleNamespace:
        self.enqueued_raw_event_ids.append(raw_event_id)
        return SimpleNamespace(id=uuid.uuid4(), payload={"raw_event_id": str(raw_event_id)})


@pytest.fixture()
def encryptor() -> FieldEncryptor:
    key = base64.b64encode(b"x" * 32).decode("ascii")
    return FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="test", keys={"test": key})
    )


def decrypt_raw_payload(encryptor: FieldEncryptor, row: SimpleNamespace) -> dict[str, Any]:
    text = encryptor.decrypt_text(
        row.payload_encrypted,
        AssociatedData(
            table_name="raw_events",
            column_name="payload_encrypted",
            user_id=str(row.user_id),
            row_id=str(row.id),
        ),
    )
    return json.loads(text)


@pytest.mark.asyncio()
async def test_valid_browser_batch_encrypts_sanitized_payload_and_enqueues(
    encryptor: FieldEncryptor,
) -> None:
    user_id = uuid.uuid4()
    source = SimpleNamespace(
        id=uuid.uuid4(), user_id=user_id, source_type=SourceType.CHROME_EXTENSION
    )
    raw_repo = FakeRawEventRepository()
    queue = FakeQueueOutboxService()
    service = IngestionService(encryptor=encryptor, raw_events=raw_repo, queue_outbox=queue)
    started_at = datetime(2025, 1, 1, 12, tzinfo=UTC)

    result = await service.ingest_browser_batch(
        FakeSession(),
        source=source,
        events=[
            BrowserEventInput(
                external_event_id="tab-1",
                url="https://www.Example.com/path?lesson=1&token=secret#frag",
                title="Example lesson",
                started_at=started_at,
                duration_seconds=125,
            )
        ],
    )

    assert result.accepted == 1
    assert result.duplicates == 0
    assert queue.enqueued_raw_event_ids == [raw_repo.rows[0].id]
    stored = raw_repo.rows[0]
    assert stored.source_type is SourceType.CHROME_EXTENSION
    assert stored.privacy_level is PrivacyLevel.METADATA_ONLY
    assert stored.confidence == Decimal("0.950")
    payload = decrypt_raw_payload(encryptor, stored)
    assert payload["domain"] == "example.com"
    assert payload["url"] == "https://www.Example.com/path?lesson=1&token=%5BREDACTED%5D"
    assert payload["title"] == "Example lesson"
    assert payload["duration_seconds"] == 125


def test_forbidden_browser_url_schemes_are_rejected() -> None:
    with pytest.raises(IngestionValidationError):
        canonicalize_browser_url("chrome://settings")
    with pytest.raises(IngestionValidationError):
        canonicalize_browser_url("file:///Users/me/private.txt")
    with pytest.raises(IngestionValidationError):
        canonicalize_browser_url("about:blank")


@pytest.mark.asyncio()
async def test_negative_duration_clamps_to_zero_and_duplicate_has_no_second_queue_row(
    encryptor: FieldEncryptor,
) -> None:
    user_id = uuid.uuid4()
    source = SimpleNamespace(
        id=uuid.uuid4(), user_id=user_id, source_type=SourceType.CHROME_EXTENSION
    )
    raw_repo = FakeRawEventRepository()
    queue = FakeQueueOutboxService()
    service = IngestionService(encryptor=encryptor, raw_events=raw_repo, queue_outbox=queue)
    started_at = datetime(2025, 1, 1, 12, tzinfo=UTC)
    event = BrowserEventInput(
        external_event_id="dupe-event",
        url="https://example.com/page",
        title="Page",
        started_at=started_at,
        ended_at=started_at - timedelta(seconds=30),
    )

    first = await service.ingest_browser_batch(FakeSession(), source=source, events=[event])
    second = await service.ingest_browser_batch(FakeSession(), source=source, events=[event])

    assert first.accepted == 1
    assert second.accepted == 0
    assert second.duplicates == 1
    assert len(queue.enqueued_raw_event_ids) == 1
    assert decrypt_raw_payload(encryptor, raw_repo.rows[0])["duration_seconds"] == 0


@pytest.mark.asyncio()
async def test_manual_logs_with_and_without_timestamps_use_timezone_and_idempotency(
    encryptor: FieldEncryptor,
) -> None:
    user = SimpleNamespace(id=uuid.uuid4(), timezone="Asia/Kolkata")
    source = SimpleNamespace(id=uuid.uuid4(), user_id=user.id, source_type=SourceType.MANUAL)
    raw_repo = FakeRawEventRepository()
    queue = FakeQueueOutboxService()
    service = IngestionService(
        encryptor=encryptor,
        raw_events=raw_repo,
        sources=FakeSourceRepository(source),
        queue_outbox=queue,
    )

    stamped = ManualEventRequest(
        external_event_id="manual-1",
        text="started studying ml",
        started_at=datetime(2025, 1, 1, 9, 0),
        ended_at=datetime(2025, 1, 1, 10, 0),
    )
    unstamped = ManualEventRequest(text="finished dinner")

    first = await service.ingest_manual_log(FakeSession(), user=user, event=stamped)
    duplicate = await service.ingest_manual_log(FakeSession(), user=user, event=stamped)
    no_timestamp = await service.ingest_manual_log(FakeSession(), user=user, event=unstamped)

    assert first.accepted == 1
    assert duplicate.duplicates == 1
    assert no_timestamp.accepted == 1
    assert len(queue.enqueued_raw_event_ids) == 2
    payload = decrypt_raw_payload(encryptor, raw_repo.rows[0])
    assert payload["text"] == "started studying ml"
    assert payload["started_at"].endswith("+05:30")
    assert payload["duration_seconds"] == 3600
    assert raw_repo.rows[0].privacy_level is PrivacyLevel.MANUAL_USER_TEXT


def test_manual_logs_reject_non_english_text() -> None:
    with pytest.raises(ValueError):
        ManualEventRequest(text="आज gym")


def test_ingestion_routes_reject_invalid_auth_and_do_not_require_redis() -> None:
    key = base64.b64encode(b"r" * 32).decode("ascii")
    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        field_encryption_key=key,
        active_field_encryption_key_id="test",
    )
    app = create_app(settings)

    async def fake_db():
        yield FakeSession()

    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)

    browser_response = client.post(
        "/api/v1/events/browser",
        json={
            "events": [
                {
                    "external_event_id": "event-1",
                    "url": "https://example.com",
                    "started_at": "2025-01-01T00:00:00Z",
                }
            ]
        },
    )
    manual_response = client.post("/api/v1/events/manual", json={"text": "started studying ml"})

    assert browser_response.status_code == 401
    assert manual_response.status_code == 401


def test_browser_route_commits_durable_outbox_without_redis_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = base64.b64encode(b"s" * 32).decode("ascii")
    user_id = uuid.uuid4()
    source = SimpleNamespace(
        id=uuid.uuid4(), user_id=user_id, source_type=SourceType.CHROME_EXTENSION
    )
    raw_repo = FakeRawEventRepository()
    queue = FakeQueueOutboxService()
    sessions: list[FakeSession] = []
    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        field_encryption_key=key,
        active_field_encryption_key_id="test",
    )
    app = create_app(settings)

    async def fake_db():
        session = FakeSession()
        sessions.append(session)
        yield session

    def service_factory(**kwargs: Any) -> IngestionService:
        return IngestionService(
            encryptor=kwargs["encryptor"],
            raw_events=raw_repo,
            queue_outbox=queue,
            max_duration_seconds=kwargs["max_duration_seconds"],
        )

    monkeypatch.setattr(events_routes, "IngestionService", service_factory)
    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[auth_routes.get_api_key_source] = lambda: source
    app.dependency_overrides[events_routes.get_api_key_source] = lambda: source
    client = TestClient(app)

    response = client.post(
        "/api/v1/events/browser",
        headers={"X-API-Key": "not-used-by-override"},
        json={
            "events": [
                {
                    "external_event_id": "event-1",
                    "url": "https://example.com",
                    "started_at": "2025-01-01T00:00:00Z",
                }
            ]
        },
    )

    assert response.status_code == 202
    assert response.json()["accepted"] == 1
    assert len(queue.enqueued_raw_event_ids) == 1
    assert sessions[0].committed is True
