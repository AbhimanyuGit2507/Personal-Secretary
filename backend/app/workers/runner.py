from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.queue_outbox_service import QueueOutboxService
from app.workers.jobs import (
    JobContext,
    JobMessage,
    JobRegistry,
    default_job_registry,
    persist_domain_failure,
)

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingMessage:
    stream_name: str
    message_id: str
    consumer: str | None = None
    idle_ms: int | None = None
    deliveries: int | None = None


class RedisStreamsConsumer(Protocol):
    async def xgroup_create(
        self, stream_name: str, group_name: str, *, mkstream: bool = True
    ) -> None: ...

    async def xreadgroup(
        self,
        group_name: str,
        consumer_name: str,
        streams: dict[str, str],
        *,
        count: int = 10,
        block_ms: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]: ...

    async def xack(self, stream_name: str, group_name: str, message_id: str) -> int: ...

    async def xpending(
        self,
        stream_name: str,
        group_name: str,
        *,
        count: int = 10,
    ) -> list[PendingMessage]: ...

    async def xclaim(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str,
        min_idle_ms: int,
        message_ids: list[str],
    ) -> list[tuple[str, dict[str, str]]]: ...


class RedisStreamsWorkerAdapter:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @classmethod
    def from_url(cls, redis_url: str) -> RedisStreamsWorkerAdapter:
        return cls(Redis.from_url(redis_url, decode_responses=True))

    async def xgroup_create(
        self, stream_name: str, group_name: str, *, mkstream: bool = True
    ) -> None:
        try:
            await self.redis.xgroup_create(stream_name, group_name, id="0", mkstream=mkstream)
        except Exception as exc:  # noqa: BLE001 - redis-py raises ResponseError for BUSYGROUP
            if "BUSYGROUP" not in str(exc):
                raise

    async def xreadgroup(
        self,
        group_name: str,
        consumer_name: str,
        streams: dict[str, str],
        *,
        count: int = 10,
        block_ms: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        result = await self.redis.xreadgroup(
            group_name,
            consumer_name,
            streams=cast(Any, streams),
            count=count,
            block=block_ms,
        )
        return [
            (stream, [(message_id, dict(fields)) for message_id, fields in messages])
            for stream, messages in result
        ]

    async def xack(self, stream_name: str, group_name: str, message_id: str) -> int:
        return int(await self.redis.xack(stream_name, group_name, message_id))

    async def xpending(
        self,
        stream_name: str,
        group_name: str,
        *,
        count: int = 10,
    ) -> list[PendingMessage]:
        details = await self.redis.xpending_range(
            stream_name, group_name, min="-", max="+", count=count
        )
        return [
            PendingMessage(
                stream_name=stream_name,
                message_id=str(item["message_id"]),
                consumer=str(item.get("consumer")) if item.get("consumer") is not None else None,
                idle_ms=int(item.get("time_since_delivered", 0)),
                deliveries=int(item.get("times_delivered", 0)),
            )
            for item in details
        ]

    async def xclaim(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str,
        min_idle_ms: int,
        message_ids: list[str],
    ) -> list[tuple[str, dict[str, str]]]:
        claimed = await self.redis.xclaim(
            stream_name, group_name, consumer_name, min_idle_ms, cast(Any, message_ids)
        )
        return [(message_id, dict(fields)) for message_id, fields in claimed]

    async def close(self) -> None:
        await self.redis.aclose()


class WorkerRunner:
    def __init__(
        self,
        *,
        redis: RedisStreamsConsumer,
        sessionmaker: async_sessionmaker[AsyncSession],
        streams: list[str],
        group_name: str,
        consumer_name: str,
        registry: JobRegistry | None = None,
        service: QueueOutboxService | None = None,
        batch_size: int = 10,
    ) -> None:
        self.redis = redis
        self.sessionmaker = sessionmaker
        self.streams = streams
        self.group_name = group_name
        self.consumer_name = consumer_name
        self.registry = registry or default_job_registry()
        self.service = service or QueueOutboxService()
        self.batch_size = batch_size

    async def ensure_groups(self) -> None:
        for stream in self.streams:
            await self.redis.xgroup_create(stream, self.group_name, mkstream=True)

    async def read_and_process_once(self) -> int:
        await self.ensure_groups()
        stream_ids = {stream: ">" for stream in self.streams}
        messages = await self.redis.xreadgroup(
            self.group_name,
            self.consumer_name,
            stream_ids,
            count=self.batch_size,
            block_ms=None,
        )
        processed = 0
        for stream_name, stream_messages in messages:
            for message_id, fields in stream_messages:
                if await self.process_message(stream_name, message_id, fields):
                    processed += 1
        return processed

    async def recover_pending_once(self, *, min_idle_ms: int = 0) -> int:
        await self.ensure_groups()
        recovered = 0
        for stream_name in self.streams:
            pending = await self.redis.xpending(stream_name, self.group_name, count=self.batch_size)
            message_ids = [
                item.message_id for item in pending if (item.idle_ms or 0) >= min_idle_ms
            ]
            if not message_ids:
                continue
            claimed = await self.redis.xclaim(
                stream_name,
                self.group_name,
                self.consumer_name,
                min_idle_ms,
                message_ids,
            )
            for message_id, fields in claimed:
                if await self.process_message(stream_name, message_id, fields):
                    recovered += 1
        return recovered

    async def process_message(
        self, stream_name: str, message_id: str, fields: dict[str, Any]
    ) -> bool:
        message = _job_message_from_fields(stream_name, message_id, fields)
        try:
            async with self.sessionmaker() as session:
                async with session.begin():
                    handler = self.registry.handler_for(stream_name)
                    await handler(JobContext(session=session, message=message))
            await self.redis.xack(stream_name, self.group_name, message_id)
            return True
        except Exception as exc:  # noqa: BLE001 - failure is persisted and retried/dead-lettered
            LOGGER.warning(
                "worker_job_failed",
                extra={"stream_name": stream_name, "error_class": exc.__class__.__name__},
            )
            should_ack = False
            async with self.sessionmaker() as session:
                async with session.begin():
                    await persist_domain_failure(session, message, exc.__class__.__name__)
                    should_ack = await self.service.record_worker_failure(
                        session, outbox_id=message.outbox_id, error=exc.__class__.__name__
                    )
            if should_ack:
                await self.redis.xack(stream_name, self.group_name, message_id)
            return False


def _job_message_from_fields(
    stream_name: str, message_id: str, fields: dict[str, Any]
) -> JobMessage:
    raw_payload = fields.get("payload", {})
    if isinstance(raw_payload, bytes):
        raw_payload = raw_payload.decode("utf-8")
    payload = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload)
    outbox_id = fields.get("outbox_id")
    dedupe_key = fields.get("dedupe_key")
    if isinstance(outbox_id, bytes):
        outbox_id = outbox_id.decode("utf-8")
    if isinstance(dedupe_key, bytes):
        dedupe_key = dedupe_key.decode("utf-8")
    if not isinstance(dedupe_key, str):
        raise ValueError("Redis stream message missing dedupe_key")
    return JobMessage(
        stream_name=stream_name,
        message_id=message_id,
        outbox_id=str(outbox_id) if outbox_id is not None else None,
        dedupe_key=dedupe_key,
        payload=payload,
    )
