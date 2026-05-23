from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routes import auth as auth_routes
from app.core.config import Settings, get_settings
from app.core.security import (
    TokenValidationError,
    create_access_token,
    hash_api_key,
    hash_password,
    hash_refresh_token,
    validate_access_token,
    verify_password,
)
from app.db.session import get_db_session
from app.main import create_app
from app.models.enums import SourceType
from tests.fakes.session import FakeSession


class AuthStore:
    def __init__(self) -> None:
        self.users_by_id: dict[uuid.UUID, SimpleNamespace] = {}
        self.users_by_email: dict[str, SimpleNamespace] = {}
        self.refresh_by_hash: dict[str, SimpleNamespace] = {}
        self.sources: list[SimpleNamespace] = []


class FakeUserRepository:
    store: AuthStore

    def __init__(self, session: Any) -> None:
        self.session = session

    async def count_users(self) -> int:
        return len(self.store.users_by_id)

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        user = SimpleNamespace(
            id=uuid.uuid4(),
            email=kwargs["email"].lower(),
            password_hash=kwargs["password_hash"],
            timezone=kwargs.get("timezone", "UTC"),
            display_name=kwargs.get("display_name"),
            phone_e164=kwargs.get("phone_e164"),
            is_active=True,
        )
        self.store.users_by_id[user.id] = user
        self.store.users_by_email[user.email] = user
        return user

    async def get_by_email(self, email: str) -> SimpleNamespace | None:
        return self.store.users_by_email.get(email.lower())

    async def get_by_id(self, user_id: uuid.UUID) -> SimpleNamespace | None:
        return self.store.users_by_id.get(user_id)


class FakeRefreshTokenRepository:
    store: AuthStore

    def __init__(self, session: Any) -> None:
        self.session = session

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        token = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=kwargs["user_id"],
            token_hash=kwargs["token_hash"],
            expires_at=kwargs["expires_at"],
            revoked_at=None,
            replaced_by_token_id=None,
            user_agent=kwargs.get("user_agent"),
            ip_address=kwargs.get("ip_address"),
        )
        self.store.refresh_by_hash[token.token_hash] = token
        return token

    async def get_by_hash(self, token_hash: str) -> SimpleNamespace | None:
        return self.store.refresh_by_hash.get(token_hash)

    async def revoke(
        self,
        token: SimpleNamespace,
        *,
        revoked_at: datetime,
        replaced_by_token_id: uuid.UUID | None = None,
    ) -> SimpleNamespace:
        token.revoked_at = revoked_at
        token.replaced_by_token_id = replaced_by_token_id
        return token


class FakeUserSourceRepository:
    store: AuthStore

    def __init__(self, session: Any) -> None:
        self.session = session

    async def create_api_key_source(self, **kwargs: Any) -> SimpleNamespace:
        source = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=kwargs["user_id"],
            source_type=kwargs["source_type"],
            external_id=kwargs["external_id"],
            display_name=kwargs.get("display_name"),
            api_key_hash=kwargs["api_key_hash"],
            is_active=True,
            created_at=datetime.now(UTC),
        )
        self.store.sources.append(source)
        return source

    async def get_active_by_api_key_hash(self, api_key_hash: str) -> SimpleNamespace | None:
        return next(
            (
                source
                for source in self.store.sources
                if source.api_key_hash == api_key_hash and source.is_active
            ),
            None,
        )


@pytest.fixture()
def auth_client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, AuthStore, Settings]:
    store = AuthStore()
    FakeUserRepository.store = store
    FakeRefreshTokenRepository.store = store
    FakeUserSourceRepository.store = store
    monkeypatch.setattr(auth_routes, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(auth_routes, "RefreshTokenRepository", FakeRefreshTokenRepository)
    monkeypatch.setattr(auth_routes, "UserSourceRepository", FakeUserSourceRepository)

    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        jwt_secret="test-secret-value-that-is-at-least-32-bytes",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )
    app = create_app(settings)

    async def fake_db():
        yield FakeSession()

    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app), store, settings


def test_password_hashing_round_trips_without_plaintext_storage() -> None:
    password_hash = hash_password("correct horse battery staple")

    assert password_hash != "correct horse battery staple"
    assert verify_password("correct horse battery staple", password_hash)
    assert not verify_password("wrong", password_hash)


def test_jwt_validation_and_expiration() -> None:
    token = create_access_token(
        subject="user-1",
        secret_key="secret-value-that-is-at-least-32-bytes-long",
        expires_delta=timedelta(minutes=15),
    )
    assert (
        validate_access_token(
            token, secret_key="secret-value-that-is-at-least-32-bytes-long"
        ).subject
        == "user-1"
    )

    expired = create_access_token(
        subject="user-1",
        secret_key="secret-value-that-is-at-least-32-bytes-long",
        expires_delta=timedelta(seconds=-1),
    )
    with pytest.raises(TokenValidationError):
        validate_access_token(expired, secret_key="secret-value-that-is-at-least-32-bytes-long")


def test_first_user_registration_guard_and_refresh_hash_storage(
    auth_client: tuple[TestClient, AuthStore, Settings],
) -> None:
    client, store, _settings = auth_client

    response = client.post(
        "/api/v1/auth/register",
        json={"email": "USER@example.com", "password": "super-secret", "timezone": "UTC"},
    )

    assert response.status_code == 201
    body = response.json()
    refresh_token = body["refresh_token"]
    assert body["user"]["email"] == "user@example.com"
    assert hash_refresh_token(refresh_token) in store.refresh_by_hash
    assert refresh_token not in store.refresh_by_hash

    blocked = client.post(
        "/api/v1/auth/register",
        json={"email": "second@example.com", "password": "super-secret", "timezone": "UTC"},
    )
    assert blocked.status_code == 403


def test_refresh_rotation_reuse_rejection_logout_and_expiration(
    auth_client: tuple[TestClient, AuthStore, Settings],
) -> None:
    client, store, _settings = auth_client
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": "user@example.com", "password": "super-secret", "timezone": "UTC"},
    ).json()
    old_refresh = registered["refresh_token"]

    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})

    assert rotated.status_code == 200
    new_refresh = rotated.json()["refresh_token"]
    old_stored = store.refresh_by_hash[hash_refresh_token(old_refresh)]
    assert old_stored.revoked_at is not None
    assert (
        old_stored.replaced_by_token_id == store.refresh_by_hash[hash_refresh_token(new_refresh)].id
    )

    reused = client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert reused.status_code == 401

    logout = client.post("/api/v1/auth/logout", json={"refresh_token": new_refresh})
    assert logout.status_code == 204
    assert store.refresh_by_hash[hash_refresh_token(new_refresh)].revoked_at is not None
    assert (
        client.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh}).status_code == 401
    )

    expired_plaintext = "expired-refresh-token-value-that-is-long-enough"
    user = next(iter(store.users_by_id.values()))
    store.refresh_by_hash[hash_refresh_token(expired_plaintext)] = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_refresh_token(expired_plaintext),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
        revoked_at=None,
        replaced_by_token_id=None,
    )
    assert (
        client.post("/api/v1/auth/refresh", json={"refresh_token": expired_plaintext}).status_code
        == 401
    )


def test_api_key_creation_stores_only_hash(
    auth_client: tuple[TestClient, AuthStore, Settings],
) -> None:
    client, store, _settings = auth_client
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": "user@example.com", "password": "super-secret", "timezone": "UTC"},
    ).json()

    response = client.post(
        "/api/v1/auth/api-keys",
        headers={"Authorization": f"Bearer {registered['access_token']}"},
        json={"source_type": SourceType.CHROME_EXTENSION.value, "external_id": "chrome-local"},
    )

    assert response.status_code == 201
    api_key = response.json()["api_key"]
    assert api_key.startswith("psk_")
    assert store.sources[0].api_key_hash == hash_api_key(api_key)
    assert store.sources[0].api_key_hash != api_key
