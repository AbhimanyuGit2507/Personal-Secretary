"""AES-256-GCM field encryption primitives and deterministic hashing helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings

ENVELOPE_VERSION = 1
NONCE_BYTES = 12
REDACTED = "[REDACTED]"


class EncryptionConfigError(ValueError):
    """Raised when field-encryption keys are missing or malformed."""


class DecryptionError(ValueError):
    """Raised when ciphertext cannot be authenticated or decrypted."""


@dataclass(frozen=True)
class AssociatedData:
    """Authenticated context that binds ciphertext to one field and owner."""

    table_name: str
    column_name: str
    user_id: str
    row_id: str | None = None

    def to_bytes(self) -> bytes:
        payload = {
            "table_name": self.table_name,
            "column_name": self.column_name,
            "row_id": self.row_id,
            "user_id": self.user_id,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class FieldEncryptionConfig:
    """Validated key ring for AES-GCM field encryption."""

    active_key_id: str
    keys: Mapping[str, bytes]

    @classmethod
    def from_base64_keys(
        cls, *, active_key_id: str, keys: Mapping[str, str]
    ) -> FieldEncryptionConfig:
        if not active_key_id:
            raise EncryptionConfigError("ACTIVE_FIELD_ENCRYPTION_KEY_ID is required")
        if active_key_id not in keys:
            raise EncryptionConfigError("active encryption key id is not present in key ring")
        decoded: dict[str, bytes] = {}
        for key_id, value in keys.items():
            decoded[key_id] = decode_base64_32_byte_key(value, key_name=key_id)
        return cls(active_key_id=active_key_id, keys=decoded)

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, production: bool | None = None
    ) -> FieldEncryptionConfig:
        source = os.environ if env is None else env
        is_production = (
            (source.get("NODE_ENV") == "production") if production is None else production
        )
        active_key_id = source.get("ACTIVE_FIELD_ENCRYPTION_KEY_ID", "v1")
        raw_key = source.get("FIELD_ENCRYPTION_KEY")
        if not raw_key:
            if is_production:
                raise EncryptionConfigError("FIELD_ENCRYPTION_KEY is required in production")
            raise EncryptionConfigError("FIELD_ENCRYPTION_KEY is required")
        keys: dict[str, str] = {active_key_id: raw_key}
        # Optional JSON map used for reading old keys during rotation.
        key_ring = source.get("FIELD_ENCRYPTION_KEYS")
        if key_ring:
            try:
                parsed = json.loads(key_ring)
            except json.JSONDecodeError as exc:
                raise EncryptionConfigError("FIELD_ENCRYPTION_KEYS must be a JSON object") from exc
            if not isinstance(parsed, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()
            ):
                raise EncryptionConfigError("FIELD_ENCRYPTION_KEYS must map key ids to base64 keys")
            keys.update(parsed)
            keys[active_key_id] = raw_key
        return cls.from_base64_keys(active_key_id=active_key_id, keys=keys)


def decode_base64_32_byte_key(value: str, *, key_name: str = "FIELD_ENCRYPTION_KEY") -> bytes:
    try:
        decoded = base64.b64decode(value, validate=True)
    except Exception as exc:  # noqa: BLE001 - normalize all base64 failures.
        raise EncryptionConfigError(f"{key_name} must be base64 encoded") from exc
    if len(decoded) != 32:
        raise EncryptionConfigError(f"{key_name} must decode to exactly 32 bytes")
    return decoded


def validate_field_encryption_config(
    env: Mapping[str, str] | None = None, *, production: bool | None = None
) -> FieldEncryptionConfig:
    """Validate field encryption env vars and return a key ring."""

    return FieldEncryptionConfig.from_env(env, production=production)


def encryptor_from_settings(settings: Settings) -> FieldEncryptor:
    """Build a field encryptor from application settings with consistent validation."""

    if not settings.field_encryption_key:
        raise EncryptionConfigError("FIELD_ENCRYPTION_KEY is required")
    return FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(
            active_key_id=settings.active_field_encryption_key_id,
            keys={settings.active_field_encryption_key_id: settings.field_encryption_key},
        )
    )


class FieldEncryptor:
    """Encrypt/decrypt field values with a versioned JSON envelope."""

    def __init__(self, config: FieldEncryptionConfig) -> None:
        self.config = config

    def encrypt(self, plaintext: bytes | str, associated_data: AssociatedData) -> bytes:
        data = plaintext.encode("utf-8") if isinstance(plaintext, str) else plaintext
        nonce = os.urandom(NONCE_BYTES)
        key_id = self.config.active_key_id
        encrypted = AESGCM(self.config.keys[key_id]).encrypt(
            nonce, data, associated_data.to_bytes()
        )
        envelope = {
            "version": ENVELOPE_VERSION,
            "key_id": key_id,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(encrypted[:-16]).decode("ascii"),
            "tag": base64.b64encode(encrypted[-16:]).decode("ascii"),
        }
        return json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def decrypt(self, envelope_bytes: bytes, associated_data: AssociatedData) -> bytes:
        try:
            envelope = json.loads(envelope_bytes.decode("utf-8"))
            if envelope.get("version") != ENVELOPE_VERSION:
                raise DecryptionError("unsupported encryption envelope version")
            key_id = envelope["key_id"]
            key = self.config.keys[key_id]
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            tag = base64.b64decode(envelope["tag"], validate=True)
            return AESGCM(key).decrypt(nonce, ciphertext + tag, associated_data.to_bytes())
        except DecryptionError:
            raise
        except (KeyError, InvalidTag, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise DecryptionError("ciphertext could not be decrypted") from exc

    def decrypt_text(self, envelope_bytes: bytes, associated_data: AssociatedData) -> str:
        return self.decrypt(envelope_bytes, associated_data).decode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(value: str) -> str:
    return sha256_bytes(value.encode("utf-8"))


def canonical_json_sha256(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return sha256_bytes(encoded)
