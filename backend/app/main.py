from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.router import router as api_v1_router
from app.core.config import Settings, get_settings
from app.core.encryption import validate_field_encryption_config
from app.core.logging import configure_logging
from app.core.middleware import RequestSizeLimitMiddleware
from app.db.session import check_postgres_ready, close_engine

logger = logging.getLogger(__name__)


async def check_redis_ready(settings: Settings | None = None) -> tuple[bool, str | None]:
    current_settings = settings or get_settings()
    redis = Redis.from_url(current_settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
    try:
        await redis.ping()
    except Exception as exc:  # noqa: BLE001 - readiness must report dependency failure class
        return False, exc.__class__.__name__
    finally:
        await redis.aclose()
    return True, None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    logger.info("application_starting", extra={"app_env": settings.app_env})
    yield
    await close_engine()
    logger.info("application_stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    current_settings = settings or get_settings()
    configure_logging(current_settings.log_level)
    if current_settings.is_production:
        validate_field_encryption_config(
            {
                "FIELD_ENCRYPTION_KEY": current_settings.field_encryption_key or "",
                "ACTIVE_FIELD_ENCRYPTION_KEY_ID": current_settings.active_field_encryption_key_id,
            },
            production=True,
        )
    app = FastAPI(
        title=current_settings.app_name,
        debug=current_settings.debug,
        lifespan=lifespan,
    )
    app.state.settings = current_settings

    if current_settings.request_max_bytes > 0:
        app.add_middleware(
            RequestSizeLimitMiddleware,
            max_bytes=current_settings.request_max_bytes,
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=current_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if current_settings.trusted_hosts and current_settings.trusted_hosts != ["*"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=current_settings.trusted_hosts)

    app.include_router(api_v1_router, prefix=current_settings.api_v1_prefix)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(response: Response) -> dict[str, Any]:
        postgres_ok, postgres_error = await check_postgres_ready(current_settings)
        redis_ok, redis_error = await check_redis_ready(current_settings)
        ready = postgres_ok and redis_ok
        if not ready:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "ready" if ready else "not_ready",
            "checks": {
                "postgres": {"ok": postgres_ok, "error": postgres_error},
                "redis": {"ok": redis_ok, "error": redis_error},
            },
        }

    return app


app = create_app()
