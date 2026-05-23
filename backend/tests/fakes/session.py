from __future__ import annotations

import uuid


class FakeSession:
    def __init__(self) -> None:
        self.committed = False
        self.enqueued_maintenance: list[tuple[str, uuid.UUID]] = []

    async def commit(self) -> None:
        self.committed = True

    async def flush(self) -> None:
        return None
