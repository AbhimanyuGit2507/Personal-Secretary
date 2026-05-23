"""Privacy-preserving URL helpers."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

CREDENTIAL_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "password",
        "passwd",
        "secret",
        "key",
        "api_key",
        "auth",
        "code",
        "session",
        "jwt",
    }
)
REDACTION_PLACEHOLDER = "[REDACTED]"


def redact_credential_url_params(
    url: str, *, credential_keys: set[str] | frozenset[str] = CREDENTIAL_QUERY_KEYS
) -> str:
    """Redact credential-like query values and always remove URL fragments.

    Non-credential query parameters are preserved to keep analytics value.
    Parameter-name matching is case-insensitive.
    """

    parts = urlsplit(url)
    sensitive = {key.lower() for key in credential_keys}
    query_items = [
        (key, REDACTION_PLACEHOLDER if key.lower() in sensitive else value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query_items, doseq=True), "")
    )
