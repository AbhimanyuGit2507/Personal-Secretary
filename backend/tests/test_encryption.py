from __future__ import annotations

import base64
import json

import pytest

from app.core.encryption import (
    AssociatedData,
    DecryptionError,
    EncryptionConfigError,
    FieldEncryptionConfig,
    FieldEncryptor,
    canonical_json_sha256,
    sha256_text,
    validate_field_encryption_config,
)
from app.core.privacy import redact_credential_url_params


def b64(byte: int) -> str:
    return base64.b64encode(bytes([byte]) * 32).decode("ascii")


def associated_data(user_id: str = "user-1", row_id: str | None = "row-1") -> AssociatedData:
    return AssociatedData(
        table_name="raw_events", column_name="payload_encrypted", row_id=row_id, user_id=user_id
    )


def test_encrypt_decrypt_round_trip_and_versioned_envelope() -> None:
    encryptor = FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="v1", keys={"v1": b64(1)})
    )

    ciphertext = encryptor.encrypt(b'{"hello":"world"}', associated_data())

    envelope = json.loads(ciphertext)
    assert envelope["version"] == 1
    assert envelope["key_id"] == "v1"
    assert set(envelope) == {"version", "key_id", "nonce", "ciphertext", "tag"}
    assert encryptor.decrypt(ciphertext, associated_data()) == b'{"hello":"world"}'


def test_random_nonces_make_ciphertext_differ() -> None:
    encryptor = FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="v1", keys={"v1": b64(2)})
    )

    first = json.loads(encryptor.encrypt("same", associated_data()))
    second = json.loads(encryptor.encrypt("same", associated_data()))

    assert first["nonce"] != second["nonce"]
    assert first["ciphertext"] != second["ciphertext"]


def test_associated_data_mismatch_fails() -> None:
    encryptor = FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="v1", keys={"v1": b64(3)})
    )
    ciphertext = encryptor.encrypt("secret", associated_data(user_id="user-1"))

    with pytest.raises(DecryptionError):
        encryptor.decrypt(ciphertext, associated_data(user_id="user-2"))


def test_wrong_key_fails() -> None:
    ciphertext = FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="v1", keys={"v1": b64(4)})
    ).encrypt("secret", associated_data())
    wrong_key_encryptor = FieldEncryptor(
        FieldEncryptionConfig.from_base64_keys(active_key_id="v1", keys={"v1": b64(5)})
    )

    with pytest.raises(DecryptionError):
        wrong_key_encryptor.decrypt(ciphertext, associated_data())


def test_invalid_production_key_config_fails_startup_validation() -> None:
    with pytest.raises(EncryptionConfigError):
        validate_field_encryption_config({"NODE_ENV": "production"}, production=True)
    with pytest.raises(EncryptionConfigError):
        validate_field_encryption_config(
            {"NODE_ENV": "production", "FIELD_ENCRYPTION_KEY": base64.b64encode(b"short").decode()},
            production=True,
        )


def test_read_old_write_new_rotation() -> None:
    old_config = FieldEncryptionConfig.from_base64_keys(active_key_id="old", keys={"old": b64(6)})
    old_ciphertext = FieldEncryptor(old_config).encrypt("legacy", associated_data())

    rotated_config = FieldEncryptionConfig.from_base64_keys(
        active_key_id="new", keys={"old": b64(6), "new": b64(7)}
    )
    rotated_encryptor = FieldEncryptor(rotated_config)
    new_ciphertext = rotated_encryptor.encrypt("fresh", associated_data())

    assert rotated_encryptor.decrypt_text(old_ciphertext, associated_data()) == "legacy"
    assert json.loads(new_ciphertext)["key_id"] == "new"
    assert rotated_encryptor.decrypt_text(new_ciphertext, associated_data()) == "fresh"


def test_hash_helpers_are_deterministic() -> None:
    assert sha256_text("abc") == sha256_text("abc")
    assert canonical_json_sha256({"b": 2, "a": 1}) == canonical_json_sha256({"a": 1, "b": 2})


def test_url_redaction_preserves_analytics_params_and_removes_fragment() -> None:
    redacted = redact_credential_url_params(
        "https://example.com/path?utm_source=newsletter&token=abc&API_KEY=def&page=3#secret-fragment"
    )

    assert "utm_source=newsletter" in redacted
    assert "page=3" in redacted
    assert "token=%5BREDACTED%5D" in redacted
    assert "API_KEY=%5BREDACTED%5D" in redacted
    assert "secret-fragment" not in redacted
