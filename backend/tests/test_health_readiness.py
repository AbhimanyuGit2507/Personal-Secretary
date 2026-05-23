from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def _settings() -> Settings:
    return Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )


def test_health_succeeds_without_dependency_checks(monkeypatch):
    async def fail_postgres(settings=None):  # noqa: ANN001
        raise AssertionError("healthz must not check postgres")

    async def fail_redis(settings=None):  # noqa: ANN001
        raise AssertionError("healthz must not check redis")

    monkeypatch.setattr("app.main.check_postgres_ready", fail_postgres)
    monkeypatch.setattr("app.main.check_redis_ready", fail_redis)

    client = TestClient(create_app(_settings()))
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_reports_postgres_failure_distinctly(monkeypatch):
    async def postgres_down(settings=None):  # noqa: ANN001
        return False, "PostgresUnavailable"

    async def redis_up(settings=None):  # noqa: ANN001
        return True, None

    monkeypatch.setattr("app.main.check_postgres_ready", postgres_down)
    monkeypatch.setattr("app.main.check_redis_ready", redis_up)

    client = TestClient(create_app(_settings()))
    response = client.get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["postgres"] == {"ok": False, "error": "PostgresUnavailable"}
    assert body["checks"]["redis"] == {"ok": True, "error": None}


def test_readiness_reports_redis_failure_distinctly(monkeypatch):
    async def postgres_up(settings=None):  # noqa: ANN001
        return True, None

    async def redis_down(settings=None):  # noqa: ANN001
        return False, "RedisUnavailable"

    monkeypatch.setattr("app.main.check_postgres_ready", postgres_up)
    monkeypatch.setattr("app.main.check_redis_ready", redis_down)

    client = TestClient(create_app(_settings()))
    response = client.get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["postgres"] == {"ok": True, "error": None}
    assert body["checks"]["redis"] == {"ok": False, "error": "RedisUnavailable"}


def test_readiness_succeeds_when_dependencies_are_ready(monkeypatch):
    async def postgres_up(settings=None):  # noqa: ANN001
        return True, None

    async def redis_up(settings=None):  # noqa: ANN001
        return True, None

    monkeypatch.setattr("app.main.check_postgres_ready", postgres_up)
    monkeypatch.setattr("app.main.check_redis_ready", redis_up)

    client = TestClient(create_app(_settings()))
    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
