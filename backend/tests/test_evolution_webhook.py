from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.routes import webhooks as webhook_routes
from app.core.config import Settings, get_settings
from app.core.encryption import AssociatedData, FieldEncryptionConfig, FieldEncryptor
from app.db.session import get_db_session
from app.main import create_app
from app.models.enums import MessageDirection, PrivacyLevel, ProcessingStatus, SourceType
from app.services import evolution_service
from app.services.evolution_service import (
    EvolutionClient,
    EvolutionOutboxSender,
    EvolutionSendResult,
    EvolutionWebhookService,
    candidate_kind,
    normalize_whatsapp_phone,
    parse_evolution_inbound,
)


def _key() -> str:
    return base64.b64encode(b"0" * 32).decode("ascii")


def _encryptor() -> FieldEncryptor:
    return FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(
            active_key_id="test",
            keys={"test": _key()},
        )
    )


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0
        self.flushes = 0
        self.objects: dict[uuid.UUID, Any] = {}

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        self.flushes += 1

    async def get(self, model: object, entity_id: uuid.UUID | str) -> Any:
        del model
        return self.objects.get(uuid.UUID(str(entity_id)))


class Store:
    def __init__(self) -> None:
        self.user = SimpleNamespace(id=uuid.uuid4(), phone_e164="+15551234567", is_active=True)
        self.source = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=self.user.id,
            source_type=SourceType.WHATSAPP,
            external_id="+15551234567",
            is_active=True,
        )
        self.messages: dict[str, SimpleNamespace] = {}
        self.raw_events: dict[tuple[uuid.UUID, str], SimpleNamespace] = {}
        self.enqueued_raw: list[uuid.UUID] = []


class FakeWhatsAppMessageRepository:
    store: Store

    def __init__(self, session: Any) -> None:
        self.session = session

    async def get_by_evolution_message_id(self, evolution_message_id: str) -> Any:
        return self.store.messages.get(evolution_message_id)

    async def create(self, **kwargs: Any) -> Any:
        message = SimpleNamespace(**kwargs)
        self.store.messages[message.evolution_message_id] = message
        return message


class FakeIdentityRepository:
    store: Store

    def __init__(self, session: Any) -> None:
        self.session = session

    async def find_user_by_phone(self, phone_e164: str) -> Any:
        return self.store.user if phone_e164 == self.store.user.phone_e164 else None

    async def find_active_whatsapp_source(self, external_id: str) -> Any:
        return self.store.source if external_id == self.store.source.external_id else None

    async def get_or_create_whatsapp_source(self, **kwargs: Any) -> Any:
        self.store.source.external_id = kwargs["external_id"]
        self.store.source.user_id = kwargs["user_id"]
        return self.store.source


class FakeRawEventRepository:
    store: Store

    def __init__(self, session: Any) -> None:
        self.session = session

    async def get_by_source_external_id(
        self,
        *,
        source_id: uuid.UUID,
        external_event_id: str,
    ) -> Any:
        return self.store.raw_events.get((source_id, external_event_id))

    async def create(self, **kwargs: Any) -> Any:
        raw = SimpleNamespace(**kwargs)
        self.store.raw_events[(raw.source_id, raw.external_event_id)] = raw
        return raw


class FakeQueueService:
    def __init__(self, store: Store) -> None:
        self.store = store

    async def enqueue_raw_event(self, session: Any, raw_event_id: uuid.UUID) -> None:
        del session
        self.store.enqueued_raw.append(raw_event_id)


@pytest.fixture()
def patched_evolution_repositories(monkeypatch: pytest.MonkeyPatch) -> Store:
    store = Store()
    FakeWhatsAppMessageRepository.store = store
    FakeIdentityRepository.store = store
    FakeRawEventRepository.store = store
    monkeypatch.setattr(
        evolution_service,
        "WhatsAppMessageRepository",
        FakeWhatsAppMessageRepository,
    )
    monkeypatch.setattr(evolution_service, "WhatsAppIdentityRepository", FakeIdentityRepository)
    monkeypatch.setattr(evolution_service, "RawEventRepository", FakeRawEventRepository)
    return store


def _payload(message_id: str = "wamid-1", body: str = "started studying ml") -> dict[str, Any]:
    return {
        "event": "messages.upsert",
        "instance": "personal",
        "data": {
            "key": {"id": message_id, "remoteJid": "15551234567@s.whatsapp.net", "fromMe": False},
            "message": {"conversation": body},
            "messageTimestamp": 1_700_000_000,
        },
    }


def test_parse_evolution_payload_and_candidate_kind() -> None:
    inbound = parse_evolution_inbound(_payload(body="what should i study today?"))

    assert inbound.evolution_message_id == "wamid-1"
    assert inbound.sender_phone == "+15551234567"
    assert inbound.body == "what should i study today?"
    assert candidate_kind(inbound.body) == "question_candidate"
    assert candidate_kind("learn backend by july") == "goal_candidate"
    assert candidate_kind("going to gym") == "activity_candidate"
    assert normalize_whatsapp_phone("+1 (555) 123-4567@s.whatsapp.net") == "+15551234567"


@pytest.mark.asyncio
async def test_webhook_ingestion_maps_sender_encrypts_and_enqueues_raw_event(
    patched_evolution_repositories: Store,
) -> None:
    store = patched_evolution_repositories
    encryptor = _encryptor()
    service = EvolutionWebhookService(
        session=FakeSession(),
        encryptor=encryptor,
        queue_service=FakeQueueService(store),  # type: ignore[arg-type]
    )

    result = await service.ingest_payload(_payload())

    assert result.accepted and not result.duplicate and result.mapped
    assert len(store.messages) == 1
    message = store.messages["wamid-1"]
    assert message.direction == MessageDirection.INBOUND
    assert b"started studying ml" not in message.body_encrypted
    assert (
        encryptor.decrypt_text(
            message.body_encrypted,
            AssociatedData(
                table_name="whatsapp_messages",
                column_name="body_encrypted",
                user_id=str(store.user.id),
                row_id=str(message.id),
            ),
        )
        == "started studying ml"
    )
    assert len(store.raw_events) == 1
    raw = next(iter(store.raw_events.values()))
    assert raw.source_type == SourceType.WHATSAPP
    assert raw.event_type == "activity_candidate"
    assert raw.privacy_level == PrivacyLevel.MANUAL_USER_TEXT
    assert raw.processing_status == ProcessingStatus.PENDING
    assert store.enqueued_raw == [raw.id]


@pytest.mark.asyncio
async def test_duplicate_evolution_message_is_idempotent(
    patched_evolution_repositories: Store,
) -> None:
    store = patched_evolution_repositories
    service = EvolutionWebhookService(
        session=FakeSession(),
        encryptor=_encryptor(),
        queue_service=FakeQueueService(store),  # type: ignore[arg-type]
    )

    first = await service.ingest_payload(_payload())
    second = await service.ingest_payload(_payload())

    assert first.whatsapp_message_id == second.whatsapp_message_id
    assert second.duplicate
    assert len(store.messages) == 1
    assert len(store.raw_events) == 1
    assert len(store.enqueued_raw) == 1


def test_webhook_route_verifies_secret_and_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        evolution_webhook_secret="webhook-secret",
        field_encryption_key=_key(),
        active_field_encryption_key_id="test",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )
    fake_session = FakeSession()

    class FakeRouteService:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def ingest_payload(self, payload: dict[str, Any]) -> Any:
            assert payload["event"] == "message"
            return SimpleNamespace(
                duplicate=False,
                mapped=True,
                whatsapp_message_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
                raw_event_id=None,
            )

    monkeypatch.setattr(webhook_routes, "EvolutionWebhookService", FakeRouteService)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def fake_db():
        yield fake_session

    app.dependency_overrides[get_db_session] = fake_db
    client = TestClient(app)

    assert client.post("/api/v1/webhooks/evolution", json={"event": "message"}).status_code == 401
    response = client.post(
        "/api/v1/webhooks/evolution",
        json={"event": "message"},
        headers={"X-Webhook-Token": "webhook-secret"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "accepted"
    assert fake_session.commits == 1


class FakeOutboxSession(FakeSession):
    pass


class FakeClient:
    def __init__(self, results: list[EvolutionSendResult]) -> None:
        self.results = results
        self.calls: list[dict[str, str | None]] = []

    async def send_text(
        self,
        *,
        to: str,
        body: str,
        idempotency_key: str | None = None,
    ) -> EvolutionSendResult:
        self.calls.append({"to": to, "body": body, "idempotency_key": idempotency_key})
        return self.results.pop(0)


def _outbox_message(
    encryptor: FieldEncryptor,
    *,
    status: Any = None,
    provider_id: str | None = None,
) -> Any:
    message_id = uuid.uuid4()
    user_id = uuid.uuid4()
    encrypted = encryptor.encrypt(
        "hello from worker",
        AssociatedData(
            table_name="outbox_messages",
            column_name="body_encrypted",
            user_id=str(user_id),
            row_id=str(message_id),
        ),
    )
    from app.models.communication import OutboxMessage
    from app.models.enums import OutboxChannel, OutboxStatus

    return OutboxMessage(
        id=message_id,
        user_id=user_id,
        channel=OutboxChannel.WHATSAPP,
        recipient="+15551234567",
        body_encrypted=encrypted,
        status=status or OutboxStatus.QUEUED,
        provider_message_id=provider_id,
        attempt_count=0,
    )


@pytest.mark.asyncio
async def test_outbox_send_success_uses_outbox_id_idempotency_key() -> None:
    encryptor = _encryptor()
    message = _outbox_message(encryptor)
    session = FakeOutboxSession()
    session.objects[message.id] = message
    client = FakeClient([EvolutionSendResult.success("provider-1")])

    await EvolutionOutboxSender(
        session=session,  # type: ignore[arg-type]
        client=client,  # type: ignore[arg-type]
        encryptor=encryptor,
    ).send_message(message.id)

    assert message.status.value == "sent"
    assert message.provider_message_id == "provider-1"
    assert message.provider_idempotency_key == str(message.id)
    assert client.calls == [
        {"to": "+15551234567", "body": "hello from worker", "idempotency_key": str(message.id)}
    ]


@pytest.mark.asyncio
async def test_outbox_send_retryable_nonretryable_unknown_and_duplicate_protection() -> None:
    encryptor = _encryptor()

    retry_message = _outbox_message(encryptor)
    retry_session = FakeOutboxSession()
    retry_session.objects[retry_message.id] = retry_message
    retry_client = FakeClient([EvolutionSendResult.retryable_failure("HTTP 503")])
    await EvolutionOutboxSender(
        session=retry_session,
        client=retry_client,
        encryptor=encryptor,  # type: ignore[arg-type]
    ).send_message(retry_message.id)
    assert retry_message.status.value == "queued"
    assert retry_message.next_attempt_at is not None

    failed_message = _outbox_message(encryptor)
    failed_session = FakeOutboxSession()
    failed_session.objects[failed_message.id] = failed_message
    failed_client = FakeClient([EvolutionSendResult.permanent_failure("HTTP 422")])
    await EvolutionOutboxSender(
        session=failed_session,
        client=failed_client,
        encryptor=encryptor,  # type: ignore[arg-type]
    ).send_message(failed_message.id)
    assert failed_message.status.value == "failed"

    unknown_message = _outbox_message(encryptor)
    unknown_session = FakeOutboxSession()
    unknown_session.objects[unknown_message.id] = unknown_message
    unknown_client = FakeClient([EvolutionSendResult.unknown_after_send("TimeoutError")])
    await EvolutionOutboxSender(
        session=unknown_session,
        client=unknown_client,
        encryptor=encryptor,  # type: ignore[arg-type]
    ).send_message(unknown_message.id)
    assert unknown_message.status.value == "unknown_after_send"
    assert unknown_message.provider_idempotency_key == str(unknown_message.id)

    sent_message = _outbox_message(encryptor, provider_id="provider-already-sent")
    sent_session = FakeOutboxSession()
    sent_session.objects[sent_message.id] = sent_message
    duplicate_client = FakeClient([EvolutionSendResult.success("should-not-send")])
    await EvolutionOutboxSender(
        session=sent_session,
        client=duplicate_client,
        encryptor=encryptor,  # type: ignore[arg-type]
    ).send_message(sent_message.id)
    assert duplicate_client.calls == []


class FailSecondFlushSession(FakeOutboxSession):
    async def flush(self) -> None:
        self.flushes += 1
        if self.flushes == 2:
            raise SQLAlchemyError("simulated status persist failure")


@pytest.mark.asyncio
async def test_provider_accepted_but_status_persist_failed_marks_unknown() -> None:
    encryptor = _encryptor()
    message = _outbox_message(encryptor)
    session = FailSecondFlushSession()
    session.objects[message.id] = message
    client = FakeClient([EvolutionSendResult.success("provider-accepted")])

    with pytest.raises(SQLAlchemyError):
        await EvolutionOutboxSender(
            session=session,  # type: ignore[arg-type]
            client=client,  # type: ignore[arg-type]
            encryptor=encryptor,
        ).send_message(message.id)

    assert client.calls
    assert message.status.value == "unknown_after_send"
    assert message.provider_idempotency_key == str(message.id)
    assert message.next_attempt_at is not None


@pytest.mark.asyncio
async def test_evolution_client_maps_success_and_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[urllib_request_marker] = []

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"key":{"id":"provider-42"}}'

    class urllib_request_marker:  # noqa: N801 - local marker for captured urllib Request
        pass

    def fake_urlopen(request: Any, timeout: float) -> Response:
        del timeout
        requests.append(request)  # type: ignore[arg-type]
        return Response()

    monkeypatch.setattr(evolution_service.urllib.request, "urlopen", fake_urlopen)
    result = await EvolutionClient(
        base_url="https://evolution.test",
        instance="personal",
        api_key="secret",
    ).send_text(to="+15551234567", body="hello", idempotency_key="outbox-id")

    assert result.accepted
    assert result.provider_message_id == "provider-42"
    body = json.loads(requests[0].data.decode("utf-8"))  # type: ignore[attr-defined]
    assert body["reference"] == "outbox-id"
    assert body["idempotencyKey"] == "outbox-id"
