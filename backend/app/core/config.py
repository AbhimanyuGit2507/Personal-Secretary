from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any

from pydantic import AnyUrl, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Personal Secretary"
    app_env: str = "local"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    trusted_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "testserver"]
    )
    database_url: str = (
        "postgresql+asyncpg://personal_secretary:personal_secretary"
        "@localhost:5432/personal_secretary"
    )
    redis_url: str = "redis://localhost:6379/0"
    worker_consumer_name: str = "local-worker"
    field_encryption_key: str | None = None
    active_field_encryption_key_id: str = "local"
    jwt_secret: str = "local-development-jwt-secret-change-me"
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    allow_admin_bootstrap_registration: bool = False
    evolution_webhook_secret: str | None = None
    evolution_base_url: str | None = None
    evolution_instance: str | None = None
    evolution_api_key: str | None = None
    evolution_timeout_seconds: float = 10.0
    request_max_bytes: int = 26 * 1024 * 1024
    import_upload_max_bytes: int = 25 * 1024 * 1024
    import_max_rows: int = 50_000
    ingestion_rate_limit_enabled: bool = False
    ingestion_rate_limit_per_minute: int = 600
    ingestion_max_duration_seconds: int = 86_400
    worker_concurrency: int = 1
    worker_batch_size: int = 10
    worker_poll_interval_seconds: float = 1.0
    worker_pending_min_idle_ms: int = 60_000
    queue_max_job_attempts: int = 5
    queue_retry_base_seconds: int = 30
    session_gap_minutes: int = 30
    short_distraction_seconds: int = 300

    @field_validator("api_v1_prefix")
    @classmethod
    def api_prefix_must_start_with_slash(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("API_V1_PREFIX must start with '/'")
        return value.rstrip("/") or "/"

    @field_validator("cors_origins", "trusted_hosts", mode="before")
    @classmethod
    def parse_csv_or_list(cls, value: Any) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        raise TypeError("Expected comma-separated string or list")

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, value: list[str]) -> list[str]:
        for origin in value:
            if origin == "*":
                continue
            AnyUrl(origin)
        return value

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"prod", "production"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
