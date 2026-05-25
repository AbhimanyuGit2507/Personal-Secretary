from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import WebhookVerificationError, verify_evolution_webhook
from app.db.session import get_db_session
from app.services.evolution_service import (
    EvolutionPayloadError,
    EvolutionWebhookService,
    field_encryptor_from_settings,
)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
SessionDependency = Callable[[], AsyncIterator[AsyncSession]]


async def _open_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Open DB session after webhook verification.

    Keeping this out of FastAPI's dependency graph lets invalid webhook requests be
    rejected without touching PostgreSQL, preserving Task-3 security behavior.
    """

    dependency = cast(
        SessionDependency,
        request.app.dependency_overrides.get(get_db_session, get_db_session),
    )
    async for session in dependency():
        yield session


@router.post("/evolution")
async def evolution_webhook(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    body = await request.body()
    try:
        verify_evolution_webhook(
            body=body,
            headers=request.headers,
            webhook_secret=settings.evolution_webhook_secret,
        )
    except WebhookVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid webhook"
        ) from exc

    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid json") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid payload")

    try:
        async for session in _open_session(request):
            result = await EvolutionWebhookService(
                session=session,
                encryptor=field_encryptor_from_settings(settings),
            ).ingest_payload(payload)
            await session.commit()
            return {
                "status": "accepted",
                "duplicate": result.duplicate,
                "mapped": result.mapped,
                "whatsapp_message_id": str(result.whatsapp_message_id)
                if result.whatsapp_message_id
                else None,
                "raw_event_id": str(result.raw_event_id) if result.raw_event_id else None,
            }
    except EvolutionPayloadError as exc:
        raise HTTPException(status_code=status.HTTP_202_ACCEPTED, detail=str(exc)) from exc

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="database unavailable",
    )
