from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from app.workers.runner import PendingMessage


@dataclass
class _PendingEntry:
    stream_name: str
    message_id: str
    consumer: str
    deliveries: int = 1
    idle_ms: int = 0


class FakeRedisStreams:
    """Deterministic in-memory Redis Streams fake for dispatcher/worker tests."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = defaultdict(list)
        self.groups: dict[tuple[str, str], dict[str, Any]] = {}
        self.pending: dict[tuple[str, str, str], _PendingEntry] = {}
        self.fail_xadd = False
        self.xadd_calls = 0
        self.xack_calls: list[tuple[str, str, str]] = []
        self.xreadgroup_block_ms: list[int | None] = []

    async def xadd(self, stream_name: str, fields: dict[str, str]) -> str:
        self.xadd_calls += 1
        if self.fail_xadd:
            raise ConnectionError("redis unavailable")
        message_id = f"{len(self.streams[stream_name]) + 1}-0"
        self.streams[stream_name].append((message_id, dict(fields)))
        return message_id

    async def xgroup_create(
        self, stream_name: str, group_name: str, *, mkstream: bool = True
    ) -> None:
        if mkstream:
            self.streams.setdefault(stream_name, [])
        self.groups.setdefault((stream_name, group_name), {"last_index": 0})

    async def xreadgroup(
        self,
        group_name: str,
        consumer_name: str,
        streams: dict[str, str],
        *,
        count: int = 10,
        block_ms: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        self.xreadgroup_block_ms.append(block_ms)
        result: list[tuple[str, list[tuple[str, dict[str, str]]]]] = []
        remaining = count
        for stream_name, start_id in streams.items():
            group = self.groups.setdefault((stream_name, group_name), {"last_index": 0})
            messages: list[tuple[str, dict[str, str]]] = []
            if start_id == ">":
                start_index = int(group["last_index"])
                while start_index < len(self.streams[stream_name]) and remaining > 0:
                    message_id, fields = self.streams[stream_name][start_index]
                    messages.append((message_id, dict(fields)))
                    self.pending[(stream_name, group_name, message_id)] = _PendingEntry(
                        stream_name=stream_name,
                        message_id=message_id,
                        consumer=consumer_name,
                    )
                    start_index += 1
                    remaining -= 1
                group["last_index"] = start_index
            else:
                for (pending_stream, pending_group, message_id), pending in list(
                    self.pending.items()
                ):
                    if (
                        pending_stream == stream_name
                        and pending_group == group_name
                        and remaining > 0
                    ):
                        fields = self._fields(stream_name, message_id)
                        if fields is not None:
                            pending.consumer = consumer_name
                            pending.deliveries += 1
                            messages.append((message_id, dict(fields)))
                            remaining -= 1
            if messages:
                result.append((stream_name, messages))
        return result

    async def xack(self, stream_name: str, group_name: str, message_id: str) -> int:
        self.xack_calls.append((stream_name, group_name, message_id))
        return 1 if self.pending.pop((stream_name, group_name, message_id), None) else 0

    async def xpending(
        self,
        stream_name: str,
        group_name: str,
        *,
        count: int = 10,
    ) -> list[PendingMessage]:
        messages = [
            PendingMessage(
                stream_name=stream_name,
                message_id=pending.message_id,
                consumer=pending.consumer,
                idle_ms=pending.idle_ms,
                deliveries=pending.deliveries,
            )
            for (pending_stream, pending_group, _), pending in self.pending.items()
            if pending_stream == stream_name and pending_group == group_name
        ]
        return messages[:count]

    async def xclaim(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str,
        min_idle_ms: int,
        message_ids: list[str],
    ) -> list[tuple[str, dict[str, str]]]:
        claimed: list[tuple[str, dict[str, str]]] = []
        for message_id in message_ids:
            pending = self.pending.get((stream_name, group_name, message_id))
            fields = self._fields(stream_name, message_id)
            if pending is not None and fields is not None and pending.idle_ms >= min_idle_ms:
                pending.consumer = consumer_name
                pending.deliveries += 1
                claimed.append((message_id, dict(fields)))
        return claimed

    def set_idle(self, stream_name: str, group_name: str, message_id: str, idle_ms: int) -> None:
        self.pending[(stream_name, group_name, message_id)].idle_ms = idle_ms

    def _fields(self, stream_name: str, message_id: str) -> dict[str, str] | None:
        for stored_id, fields in self.streams[stream_name]:
            if stored_id == message_id:
                return fields
        return None
