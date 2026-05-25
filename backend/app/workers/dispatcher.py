from __future__ import annotations

import json
import logging
from typing import Any, Protocol, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.queue_outbox_service import QueueOutboxService

LOGGER = logging.getLogger(__name__)


class RedisStreamsPublisher(Protocol):
    async def xadd(self, stream_name: str, fields: dict[str, str]) -> str: ...


class RedisStreamsAdapter:
    """Small redis.asyncio adapter to keep Redis Streams calls mockable in tests."""

    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @classmethod
    def from_url(cls, redis_url: str) -> RedisStreamsAdapter:
        return cls(Redis.from_url(redis_url, decode_responses=True))

    async def xadd(self, stream_name: str, fields: dict[str, str]) -> str:
        message_id = await self.redis.xadd(stream_name, cast(Any, fields))
        return str(message_id)

    async def close(self) -> None:
        await self.redis.aclose()


class OutboxDispatcher:
    def __init__(
        self,
        *,
        redis: RedisStreamsPublisher,
        service: QueueOutboxService | None = None,
        batch_size: int = 100,
    ) -> None:
        self.redis = redis
        self.service = service or QueueOutboxService()
        self.batch_size = batch_size

    async def dispatch_once(
        self,
        session: AsyncSession,
        *,
        crash_after_xadd: bool = False,
    ) -> int:
        rows = await self.service.claim_pending(session, limit=self.batch_size)
        published = 0
        for row in rows:
            try:
                await self.redis.xadd(
                    row.stream_name,
                    {
                        "outbox_id": str(row.id),
                        "dedupe_key": row.dedupe_key,
                        "payload": json.dumps(row.payload, sort_keys=True, separators=(",", ":")),
                    },
                )
                if crash_after_xadd:
                    raise DispatcherCrashAfterXadd("simulated crash after Redis XADD")
                await self.service.mark_published(session, row)
                published += 1
            except DispatcherCrashAfterXadd:
                raise
            except Exception as exc:  # noqa: BLE001 - outbox records sanitized failure class
                LOGGER.warning(
                    "queue_outbox_publish_failed",
                    extra={"stream_name": row.stream_name, "error_class": exc.__class__.__name__},
                )
                await self.service.mark_publish_failed(session, row, exc.__class__.__name__)
        return published

    async def run_once_with_sessionmaker(
        self, sessionmaker: async_sessionmaker[AsyncSession]
    ) -> int:
        async with sessionmaker() as session:
            async with session.begin():
                return await self.dispatch_once(session)


def decode_stream_payload(fields: dict[str, Any]) -> dict[str, Any]:
    payload = fields.get("payload", {})
    if isinstance(payload, str):
        return cast(dict[str, Any], json.loads(payload))
    if isinstance(payload, bytes):
        return cast(dict[str, Any], json.loads(payload.decode("utf-8")))
    if isinstance(payload, dict):
        return payload
    raise TypeError("Redis stream payload field must be a JSON object or JSON string")


class DispatcherCrashAfterXadd(RuntimeError):
    pass
