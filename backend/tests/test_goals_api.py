from __future__ import annotations

import asyncio
import base64
import os
import uuid

import pytest
from fastapi import HTTPException

from app.core.config import Settings
from app.main import create_app
from app.services.ingestion_service import IngestionRateLimiter


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


def _settings() -> Settings:
    return Settings(
        field_encryption_key=_key(),
        active_field_encryption_key_id="test",
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="redis://localhost:6379/15",
    )


def test_goals_router_is_registered() -> None:
    app = create_app(_settings())
    paths = {route.path for route in app.routes}
    assert "/api/v1/goals" in paths


def test_production_requires_field_encryption_key() -> None:
    settings = Settings(app_env="production", field_encryption_key=None)
    with pytest.raises(ValueError, match="FIELD_ENCRYPTION_KEY"):
        create_app(settings)


def test_production_accepts_valid_field_encryption_key() -> None:
    app = create_app(Settings(app_env="production", field_encryption_key=_key()))
    assert app.title == "Personal Secretary"


def test_rate_limiter_disabled_allows_repeated_calls() -> None:
    user_id = uuid.uuid4()
    limiter = IngestionRateLimiter(enabled=False, per_minute=1)

    async def run() -> None:
        await limiter.check(user_id=user_id)
        await limiter.check(user_id=user_id)

    asyncio.run(run())


def test_rate_limiter_rejects_after_limit() -> None:
    user_id = uuid.uuid4()
    limiter = IngestionRateLimiter(enabled=True, per_minute=1)

    async def run() -> None:
        await limiter.check(user_id=user_id)
        with pytest.raises(HTTPException) as exc_info:
            await limiter.check(user_id=user_id)
        assert exc_info.value.status_code == 429

    asyncio.run(run())
