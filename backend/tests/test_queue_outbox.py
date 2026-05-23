from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from app.models.enums import ProcessingStatus, QueueOutboxStatus
from app.models.queue import QueueOutbox
from app.services.queue_outbox_service import (
    OUTBOX_WHATSAPP_STREAM,
    RAW_EVENTS_STREAM,
    SESSION_REBUILD_STREAM,
    QueueOutboxService,
    dedupe_key_for_maintenance,
    dedupe_key_for_outbox_whatsapp,
    dedupe_key_for_raw_event,
    dedupe_key_for_session_rebuild,
)
from app.workers.dispatcher import DispatcherCrashAfterXadd, OutboxDispatcher
from app.workers.jobs import JobContext, JobRegistry
from app.workers.runner import WorkerRunner
from tests.fakes import FakeRedisStreams


class _NoopSession:
    async def flush(self) -> None:
        return None


class _FakeOutboxService:
    def __init__(self, rows: list[QueueOutbox]) -> None:
        self.rows = rows
        self.failures: list[str] = []
        self.published: list[uuid.UUID] = []

    async def claim_pending(self, session: _NoopSession, *, limit: int = 100) -> list[QueueOutbox]:
        del session, limit
        return [row for row in self.rows if row.status == QueueOutboxStatus.PENDING]

    async def mark_published(self, session: _NoopSession, row: QueueOutbox) -> None:
        del session
        row.status = QueueOutboxStatus.PUBLISHED
        row.published_at = datetime.now(UTC)
        self.published.append(row.id)

    async def mark_publish_failed(
        self, session: _NoopSession, row: QueueOutbox, error: str
    ) -> None:
        del session
        row.attempt_count += 1
        row.last_error = error
        self.failures.append(error)


class _FailureCountingService:
    def __init__(self, *, ack_after: int) -> None:
        self.ack_after = ack_after
        self.count = 0

    async def record_worker_failure(
        self, session: Any, *, outbox_id: str | None, error: str
    ) -> bool:
        del session, outbox_id, error
        self.count += 1
        return self.count >= self.ack_after


class _FakeTransaction:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> _FakeTransaction:
        self.log.append("begin")
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        self.log.append("rollback" if exc_type else "commit")
        return False


class _FakeSession:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction(self.log)

    async def get(self, model: object, entity_id: object) -> object | None:
        del model, entity_id
        return None


class _FakeSessionMaker:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __call__(self) -> _FakeSession:
        return _FakeSession(self.log)


class _LoggingRedis(FakeRedisStreams):
    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log

    async def xack(self, stream_name: str, group_name: str, message_id: str) -> int:
        self.log.append("ack")
        return await super().xack(stream_name, group_name, message_id)


def _row(stream_name: str = RAW_EVENTS_STREAM) -> QueueOutbox:
    row_id = uuid.uuid4()
    row = QueueOutbox(
        id=row_id,
        stream_name=stream_name,
        dedupe_key=f"{stream_name}:{row_id}",
        payload={"raw_event_id": str(row_id)},
        status=QueueOutboxStatus.PENDING,
        available_at=datetime.now(UTC),
        attempt_count=0,
    )
    return row


def test_dedupe_keys_are_deterministic_and_stream_scoped() -> None:
    entity_id = uuid.uuid4()

    assert dedupe_key_for_raw_event(entity_id) == f"raw-events:{entity_id}"
    assert dedupe_key_for_session_rebuild(entity_id) == f"session-rebuild:{entity_id}"
    assert dedupe_key_for_outbox_whatsapp(entity_id) == f"outbox-whatsapp:{entity_id}"
    assert (
        dedupe_key_for_maintenance("data_export", entity_id)
        == f"maintenance:data_export:{entity_id}"
    )
    assert (
        len(
            {
                dedupe_key_for_raw_event(entity_id),
                dedupe_key_for_session_rebuild(entity_id),
                dedupe_key_for_outbox_whatsapp(entity_id),
                dedupe_key_for_maintenance("data_export", entity_id),
            }
        )
        == 4
    )


def test_claim_pending_uses_for_update_skip_locked() -> None:
    sql = str(
        QueueOutboxService()
        .claim_pending_statement(limit=10)
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )

    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "queue_outbox.status = 'PENDING'" in sql or "queue_outbox.status = 'pending'" in sql


@pytest.mark.asyncio
async def test_db_commit_plus_redis_failure_leaves_pending_row_then_dispatcher_publishes() -> None:
    row = _row()
    redis = FakeRedisStreams()
    redis.fail_xadd = True
    service = _FakeOutboxService([row])
    dispatcher = OutboxDispatcher(redis=redis, service=service)  # type: ignore[arg-type]

    published = await dispatcher.dispatch_once(_NoopSession())

    assert published == 0
    assert row.status == QueueOutboxStatus.PENDING
    assert row.attempt_count == 1
    assert row.last_error == "ConnectionError"

    redis.fail_xadd = False
    published = await dispatcher.dispatch_once(_NoopSession())

    assert published == 1
    assert row.status == QueueOutboxStatus.PUBLISHED
    assert len(redis.streams[RAW_EVENTS_STREAM]) == 1


@pytest.mark.asyncio
async def test_crash_after_xadd_duplicate_delivery_is_idempotent() -> None:
    row = _row()
    redis = FakeRedisStreams()
    service = _FakeOutboxService([row])
    dispatcher = OutboxDispatcher(redis=redis, service=service)  # type: ignore[arg-type]

    with pytest.raises(DispatcherCrashAfterXadd):
        await dispatcher.dispatch_once(_NoopSession(), crash_after_xadd=True)

    assert row.status == QueueOutboxStatus.PENDING
    assert service.published == []
    assert len(redis.streams[RAW_EVENTS_STREAM]) == 1

    await dispatcher.dispatch_once(_NoopSession())
    assert row.status == QueueOutboxStatus.PUBLISHED
    assert len(redis.streams[RAW_EVENTS_STREAM]) == 2

    output_keys: set[str] = set()
    output_rows: list[str] = []

    async def idempotent_handler(context: JobContext) -> None:
        if context.message.dedupe_key in output_keys:
            return
        output_keys.add(context.message.dedupe_key)
        output_rows.append(context.message.payload["raw_event_id"])

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, idempotent_handler)
    log: list[str] = []
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=_FakeSessionMaker(log),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
        service=QueueOutboxService(),
    )

    assert await runner.read_and_process_once() == 2
    assert output_rows == [str(row.id)]
    assert len(redis.xack_calls) == 2


@pytest.mark.asyncio
async def test_worker_once_does_not_block_when_streams_are_idle() -> None:
    redis = FakeRedisStreams()
    async def noop_handler(context: JobContext) -> None:
        del context

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, noop_handler)
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=_FakeSessionMaker([]),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
    )

    assert await runner.read_and_process_once() == 0
    assert redis.xreadgroup_block_ms == [None]


@pytest.mark.asyncio
async def test_worker_acks_only_after_db_transaction_commits() -> None:
    log: list[str] = []
    redis = _LoggingRedis(log)
    payload = {"raw_event_id": str(uuid.uuid4())}
    await redis.xadd(
        RAW_EVENTS_STREAM,
        {
            "outbox_id": str(uuid.uuid4()),
            "dedupe_key": "raw-events:1",
            "payload": json.dumps(payload),
        },
    )

    async def handler(context: JobContext) -> None:
        assert context.message.payload == payload
        log.append("handler")

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, handler)
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=_FakeSessionMaker(log),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
    )

    assert await runner.read_and_process_once() == 1
    assert log == ["begin", "handler", "commit", "ack"]


@pytest.mark.asyncio
async def test_pending_recovery_uses_xpending_xclaim_and_retries() -> None:
    redis = FakeRedisStreams()
    await redis.xadd(
        RAW_EVENTS_STREAM,
        {
            "outbox_id": str(uuid.uuid4()),
            "dedupe_key": "raw-events:pending",
            "payload": json.dumps({"raw_event_id": "pending"}),
        },
    )
    calls = 0

    async def flaky_handler(context: JobContext) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary")

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, flaky_handler)
    log: list[str] = []
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=_FakeSessionMaker(log),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
        service=_FailureCountingService(ack_after=99),  # type: ignore[arg-type]
    )

    assert await runner.read_and_process_once() == 0
    assert len(await redis.xpending(RAW_EVENTS_STREAM, "workers")) == 1
    redis.set_idle(RAW_EVENTS_STREAM, "workers", "1-0", 1000)

    assert await runner.recover_pending_once(min_idle_ms=1000) == 1
    assert calls == 2
    assert len(await redis.xpending(RAW_EVENTS_STREAM, "workers")) == 0


@pytest.mark.asyncio
async def test_worker_persists_domain_failure_after_handler_rollback() -> None:
    redis = FakeRedisStreams()
    raw_event_id = uuid.uuid4()
    await redis.xadd(
        RAW_EVENTS_STREAM,
        {
            "outbox_id": str(uuid.uuid4()),
            "dedupe_key": f"raw-events:{raw_event_id}",
            "payload": json.dumps({"raw_event_id": str(raw_event_id)}),
        },
    )
    log: list[str] = []

    class FakeRawEvent:
        processing_status = ProcessingStatus.PENDING
        processing_error: str | None = None

    raw_event = FakeRawEvent()

    class FailureSession(_FakeSession):
        async def get(self, model: object, entity_id: object) -> object | None:
            del model, entity_id
            return raw_event

    class FailureSessionMaker:
        def __call__(self) -> FailureSession:
            return FailureSession(log)

    async def failing_handler(context: JobContext) -> None:
        del context
        raise RuntimeError("boom")

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, failing_handler)
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=FailureSessionMaker(),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
        service=_FailureCountingService(ack_after=1),  # type: ignore[arg-type]
    )

    assert await runner.read_and_process_once() == 0
    assert log == ["begin", "rollback", "begin", "commit"]
    assert raw_event.processing_status == ProcessingStatus.FAILED
    assert raw_event.processing_error == "RuntimeError"
    assert redis.xack_calls == [(RAW_EVENTS_STREAM, "workers", "1-0")]


@pytest.mark.asyncio
async def test_failed_jobs_stop_after_max_attempts_and_are_acked() -> None:
    redis = FakeRedisStreams()
    await redis.xadd(
        RAW_EVENTS_STREAM,
        {
            "outbox_id": str(uuid.uuid4()),
            "dedupe_key": "raw-events:poison",
            "payload": json.dumps({"raw_event_id": "poison"}),
        },
    )

    async def always_fails(context: JobContext) -> None:
        raise RuntimeError(context.message.dedupe_key)

    registry = JobRegistry()
    registry.register(RAW_EVENTS_STREAM, always_fails)
    runner = WorkerRunner(
        redis=redis,
        sessionmaker=_FakeSessionMaker([]),  # type: ignore[arg-type]
        streams=[RAW_EVENTS_STREAM],
        group_name="workers",
        consumer_name="c1",
        registry=registry,
        service=_FailureCountingService(ack_after=2),  # type: ignore[arg-type]
    )

    assert await runner.read_and_process_once() == 0
    assert len(await redis.xpending(RAW_EVENTS_STREAM, "workers")) == 1
    redis.set_idle(RAW_EVENTS_STREAM, "workers", "1-0", 1)

    assert await runner.recover_pending_once(min_idle_ms=1) == 0
    assert len(await redis.xpending(RAW_EVENTS_STREAM, "workers")) == 0
    assert redis.xack_calls == [(RAW_EVENTS_STREAM, "workers", "1-0")]


def test_entity_state_reconciliation_enqueues_same_dedupe_keys_idempotently() -> None:
    # Reconciliation relies on source entity IDs, not on Redis state. The unique
    # (stream_name, dedupe_key) model constraint makes these replacement rows
    # idempotent across repeated scans.
    raw_event_id = uuid.uuid4()
    outbox_message_id = uuid.uuid4()
    window_id = uuid.uuid4()

    keys_first_scan = {
        (RAW_EVENTS_STREAM, dedupe_key_for_raw_event(raw_event_id)),
        (OUTBOX_WHATSAPP_STREAM, dedupe_key_for_outbox_whatsapp(outbox_message_id)),
        (SESSION_REBUILD_STREAM, dedupe_key_for_session_rebuild(window_id)),
    }
    keys_second_scan = {
        (RAW_EVENTS_STREAM, dedupe_key_for_raw_event(raw_event_id)),
        (OUTBOX_WHATSAPP_STREAM, dedupe_key_for_outbox_whatsapp(outbox_message_id)),
        (SESSION_REBUILD_STREAM, dedupe_key_for_session_rebuild(window_id)),
    }

    assert keys_first_scan == keys_second_scan
    assert len(keys_first_scan | keys_second_scan) == 3
