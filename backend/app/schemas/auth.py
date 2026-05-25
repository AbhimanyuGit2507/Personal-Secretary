from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import SourceType


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    timezone: str
    display_name: str | None = None
    is_active: bool


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=1024)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    display_name: str | None = Field(default=None, max_length=255)
    phone_e164: str | None = Field(default=None, max_length=32)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if "@" not in normalized:
            raise ValueError("valid email is required")
        return normalized


class LoginRequest(BaseModel):
    email: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=32)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=32)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = 900


class AuthResponse(TokenPair):
    user: UserRead


class ApiKeyCreateRequest(BaseModel):
    source_type: SourceType = SourceType.CHROME_EXTENSION
    external_id: str = Field(min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)

    @field_validator("source_type")
    @classmethod
    def supported_api_key_sources(cls, value: SourceType) -> SourceType:
        if value not in {SourceType.CHROME_EXTENSION, SourceType.GOOGLE_HISTORY, SourceType.MANUAL}:
            raise ValueError(
                "API keys are only supported for chrome_extension, google_history, "
                "or manual clients"
            )
        return value


class ApiKeyCreateResponse(BaseModel):
    id: uuid.UUID
    source_type: SourceType
    external_id: str
    api_key: str
    created_at: datetime
