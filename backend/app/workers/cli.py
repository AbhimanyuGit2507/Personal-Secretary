from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import check_postgres_ready, close_engine, get_sessionmaker
from app.main import check_redis_ready
from app.services.queue_outbox_service import QueueOutboxService
from app.workers.dispatcher import OutboxDispatcher, RedisStreamsAdapter
from app.workers.runner import RedisStreamsWorkerAdapter, WorkerRunner

LOGGER = logging.getLogger(__name__)
STREAMS = ["raw-events", "session-rebuild", "outbox-whatsapp", "maintenance"]
GROUP_NAME = "personal-secretary-workers"


async def dispatch_once(settings: Settings) -> int:
    service = QueueOutboxService(
        max_job_attempts=settings.queue_max_job_attempts,
        retry_base_seconds=settings.queue_retry_base_seconds,
    )
    redis = RedisStreamsAdapter.from_url(settings.redis_url)
    try:
        dispatcher = OutboxDispatcher(
            redis=redis,
            service=service,
            batch_size=settings.worker_batch_size,
        )
        return await dispatcher.run_once_with_sessionmaker(get_sessionmaker(settings))
    finally:
        await redis.close()


async def worker_once(settings: Settings) -> int:
    service = QueueOutboxService(
        max_job_attempts=settings.queue_max_job_attempts,
        retry_base_seconds=settings.queue_retry_base_seconds,
    )
    redis = RedisStreamsWorkerAdapter.from_url(settings.redis_url)
    try:
        runner = WorkerRunner(
            redis=redis,
            sessionmaker=get_sessionmaker(settings),
            streams=STREAMS,
            group_name=GROUP_NAME,
            consumer_name=settings.worker_consumer_name,
            service=service,
            batch_size=settings.worker_batch_size,
        )
        recovered = await runner.recover_pending_once(
            min_idle_ms=settings.worker_pending_min_idle_ms
        )
        processed = await runner.read_and_process_once()
        return recovered + processed
    finally:
        await redis.close()


async def healthcheck(settings: Settings) -> int:
    postgres_ok, postgres_error = await check_postgres_ready(settings)
    redis_ok, redis_error = await check_redis_ready(settings)
    if postgres_ok and redis_ok:
        return 0
    LOGGER.error(
        "worker_healthcheck_failed",
        extra={"postgres_error": postgres_error, "redis_error": redis_error},
    )
    return 1


async def _loop(
    settings: Settings,
    work: Callable[[Settings], Awaitable[int]],
    *,
    name: str,
) -> None:
    while True:
        count = await work(settings)
        LOGGER.info("worker_tick", extra={"worker": name, "processed": count})
        await asyncio.sleep(settings.worker_poll_interval_seconds)


async def serve(settings: Settings) -> None:
    tasks: list[asyncio.Task[None]] = [
        asyncio.create_task(_loop(settings, dispatch_once, name="dispatcher"))
    ]
    for index in range(max(1, settings.worker_concurrency)):
        consumer_settings = settings.model_copy(
            update={"worker_consumer_name": f"{settings.worker_consumer_name}-{index + 1}"}
        )
        tasks.append(asyncio.create_task(_loop(consumer_settings, worker_once, name="worker")))
    await asyncio.gather(*tasks)


async def _main_async(command: str) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        if command == "dispatch-once":
            count = await dispatch_once(settings)
            LOGGER.info("worker_tick", extra={"worker": "dispatcher", "processed": count})
            return 0
        if command == "worker-once":
            count = await worker_once(settings)
            LOGGER.info("worker_tick", extra={"worker": "worker", "processed": count})
            return 0
        if command == "healthcheck":
            return await healthcheck(settings)
        if command == "serve":
            await serve(settings)
            return 0
    finally:
        await close_engine()
    raise ValueError(f"unsupported worker command: {command}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Personal Secretary worker runner")
    parser.add_argument(
        "command",
        choices=["serve", "dispatch-once", "worker-once", "healthcheck"],
        nargs="?",
        default="serve",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main_async(args.command)))


if __name__ == "__main__":
    main()
