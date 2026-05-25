from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_request_size_limit_rejects_large_body_before_auth() -> None:
    app = create_app(
        Settings(
            trusted_hosts=["*"],
            cors_origins=["http://localhost:3000"],
            request_max_bytes=32,
        )
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/events/manual",
            content=b"x" * 64,
            headers={"content-type": "application/json"},
        )

    assert response.status_code == 413
    assert response.text == "request body too large"


def test_request_size_limit_allows_small_body_to_reach_route() -> None:
    app = create_app(
        Settings(
            trusted_hosts=["*"],
            cors_origins=["http://localhost:3000"],
            request_max_bytes=1024,
        )
    )

    with TestClient(app) as client:
        response = client.post("/api/v1", content=b"small")

    assert response.status_code == 405
