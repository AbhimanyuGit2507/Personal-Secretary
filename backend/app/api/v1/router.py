from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.routes import auth, events, goals, imports, privacy, sessions, webhooks

router = APIRouter()
router.include_router(auth.router)
router.include_router(privacy.router)
router.include_router(webhooks.router)
router.include_router(imports.router)
router.include_router(events.router)
router.include_router(goals.router)
router.include_router(sessions.router)


@router.get("")
async def api_index() -> dict[str, str]:
    return {"status": "ok", "version": "v1"}
