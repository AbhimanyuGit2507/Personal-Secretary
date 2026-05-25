"""Authentication, token, API-key, and webhook security helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from jwt import ExpiredSignatureError, InvalidTokenError

try:  # pragma: no cover - exercised when optional dependency is installed.
    from passlib.context import CryptContext
except ImportError:  # pragma: no cover - fallback for tests before deps install.
    CryptContext = None

ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_BYTES = 48
API_KEY_BYTES = 32
ALGORITHM = "HS256"


class SecurityError(ValueError):
    """Base class for rejected credentials."""


class TokenValidationError(SecurityError):
    """Raised when a JWT cannot be validated."""


class WebhookVerificationError(SecurityError):
    """Raised when an inbound webhook fails configured verification."""


@dataclass(frozen=True)
class AccessTokenClaims:
    """Validated access token claims used by route dependencies."""

    subject: str
    expires_at: datetime
    issued_at: datetime


_pwd_context: Any = (
    CryptContext(schemes=["argon2"], deprecated="auto") if CryptContext is not None else None
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def hash_password(password: str) -> str:
    """Hash a password with Argon2 via passlib when available.

    The PBKDF2 fallback is intentionally only for minimal local test environments where
    optional dependencies have not yet been installed; pyproject declares passlib[argon2].
    """

    if not password:
        raise ValueError("password must not be empty")
    if _pwd_context is not None:
        return str(_pwd_context.hash(password))
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return "pbkdf2_sha256$200000$" + salt.hex() + "$" + digest.hex()


def verify_password(password: str, password_hash: str) -> bool:
    if _pwd_context is not None and password_hash.startswith("$argon2"):
        return bool(_pwd_context.verify(password, password_hash))
    try:
        scheme, rounds, salt_hex, digest_hex = password_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def sha256_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def generate_opaque_token(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_urlsafe(REFRESH_TOKEN_BYTES)}"


def generate_refresh_token() -> str:
    return generate_opaque_token()


def hash_refresh_token(token: str) -> str:
    return sha256_secret(token)


def generate_api_key() -> str:
    return generate_opaque_token("psk_")


def hash_api_key(api_key: str) -> str:
    return sha256_secret(api_key)


def create_access_token(
    *,
    subject: str,
    secret_key: str,
    expires_delta: timedelta = timedelta(minutes=15),
    now: datetime | None = None,
) -> str:
    issued_at = now or utc_now()
    expires_at = issued_at + expires_delta
    payload: dict[str, Any] = {
        "sub": subject,
        "type": ACCESS_TOKEN_TYPE,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(payload, secret_key, algorithm=ALGORITHM)


def validate_access_token(token: str, *, secret_key: str) -> AccessTokenClaims:
    try:
        payload = jwt.decode(token, secret_key, algorithms=[ALGORITHM])
    except ExpiredSignatureError as exc:
        raise TokenValidationError("access token expired") from exc
    except InvalidTokenError as exc:
        raise TokenValidationError("access token invalid") from exc
    if payload.get("type") != ACCESS_TOKEN_TYPE or not isinstance(payload.get("sub"), str):
        raise TokenValidationError("access token invalid")
    exp = payload.get("exp")
    iat = payload.get("iat")
    if not isinstance(exp, int) or not isinstance(iat, int):
        raise TokenValidationError("access token invalid")
    return AccessTokenClaims(
        subject=payload["sub"],
        expires_at=datetime.fromtimestamp(exp, tz=UTC),
        issued_at=datetime.fromtimestamp(iat, tz=UTC),
    )


def verify_evolution_webhook(
    *, body: bytes, headers: dict[str, str] | Any, webhook_secret: str | None
) -> None:
    """Verify Evolution webhook token or HMAC signature without logging secrets.

    Accepts either a constant-time token header (``x-webhook-token`` or ``x-evolution-token``)
    or an HMAC-SHA256 signature header (``x-evolution-signature``, ``x-signature``, or the
    common ``x-hub-signature-256`` format). A configured secret is required.
    """

    if not webhook_secret:
        raise WebhookVerificationError("webhook secret is not configured")

    def get_header(name: str) -> str | None:
        value = headers.get(name) if hasattr(headers, "get") else None
        if value is None:
            value = headers.get(name.lower()) if hasattr(headers, "get") else None
        return str(value) if value is not None else None

    for header_name in ("x-webhook-token", "x-evolution-token"):
        supplied = get_header(header_name)
        if supplied and hmac.compare_digest(supplied, webhook_secret):
            return

    expected = hmac.new(webhook_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    expected_prefixed = f"sha256={expected}"
    for header_name in ("x-evolution-signature", "x-signature", "x-hub-signature-256"):
        supplied = get_header(header_name)
        if supplied and (
            hmac.compare_digest(supplied, expected)
            or hmac.compare_digest(supplied, expected_prefixed)
        ):
            return

    raise WebhookVerificationError("webhook verification failed")
