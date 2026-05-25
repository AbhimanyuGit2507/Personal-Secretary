from __future__ import annotations

import hashlib
import hmac

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.core.security import WebhookVerificationError, verify_evolution_webhook
from app.main import create_app


def test_evolution_webhook_rejects_invalid_requests() -> None:
    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        evolution_webhook_secret="webhook-secret",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)

    assert client.post("/api/v1/webhooks/evolution", json={"event": "message"}).status_code == 401
    assert (
        client.post(
            "/api/v1/webhooks/evolution",
            json={"event": "message"},
            headers={"X-Webhook-Token": "wrong"},
        ).status_code
        == 401
    )


def test_evolution_webhook_accepts_token_or_hmac_signature() -> None:
    body = b'{"event":"message"}'
    verify_evolution_webhook(
        body=body,
        headers={"x-webhook-token": "webhook-secret"},
        webhook_secret="webhook-secret",
    )
    signature = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
    verify_evolution_webhook(
        body=body,
        headers={"x-hub-signature-256": f"sha256={signature}"},
        webhook_secret="webhook-secret",
    )
    with pytest.raises(WebhookVerificationError):
        verify_evolution_webhook(
            body=body, headers={"x-signature": "bad"}, webhook_secret="webhook-secret"
        )
