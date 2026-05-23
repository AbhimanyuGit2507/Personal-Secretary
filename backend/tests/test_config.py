from app.core.config import Settings


def test_settings_load_from_environment(monkeypatch):
    monkeypatch.setenv("APP_NAME", "Secretary Test")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("API_V1_PREFIX", "/api/v9/")
    monkeypatch.setenv("CORS_ORIGINS", "https://example.com,http://localhost:5173")
    monkeypatch.setenv("TRUSTED_HOSTS", "example.com,localhost")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@db:5432/app")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/1")
    monkeypatch.setenv("REQUEST_MAX_BYTES", "2048")
    monkeypatch.setenv("INGESTION_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("INGESTION_RATE_LIMIT_PER_MINUTE", "42")
    monkeypatch.setenv("WORKER_CONCURRENCY", "3")
    monkeypatch.setenv("WORKER_BATCH_SIZE", "7")
    monkeypatch.setenv("QUEUE_MAX_JOB_ATTEMPTS", "9")

    settings = Settings()

    assert settings.app_name == "Secretary Test"
    assert settings.is_production is True
    assert settings.debug is True
    assert settings.api_v1_prefix == "/api/v9"
    assert settings.cors_origins == ["https://example.com", "http://localhost:5173"]
    assert settings.trusted_hosts == ["example.com", "localhost"]
    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert settings.redis_url == "redis://redis:6379/1"
    assert settings.request_max_bytes == 2048
    assert settings.ingestion_rate_limit_enabled is True
    assert settings.ingestion_rate_limit_per_minute == 42
    assert settings.worker_concurrency == 3
    assert settings.worker_batch_size == 7
    assert settings.queue_max_job_attempts == 9
