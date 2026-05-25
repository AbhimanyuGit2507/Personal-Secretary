from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

SECRET_FIELD_NAMES = {
    "authorization",
    "access_token",
    "refresh_token",
    "token",
    "jwt",
    "api_key",
    "apikey",
    "key",
    "secret",
    "webhook_secret",
    "password",
    "passwd",
    "credential",
    "credentials",
    "cookie",
    "set-cookie",
}
REDACTED = "[REDACTED]"
URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+")


def _is_secret_field(name: str) -> bool:
    normalized = name.lower().replace("-", "_")
    secret_markers = ("token", "secret", "password", "api_key")
    return normalized in SECRET_FIELD_NAMES or any(part in normalized for part in secret_markers)


def _strip_url_query_and_fragment(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return value
    if not parsed.scheme or not parsed.netloc:
        return value
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def redact_url(value: str) -> str:
    """Remove query strings and fragments from URL-like strings, including embedded URLs."""

    stripped = _strip_url_query_and_fragment(value)
    if stripped != value:
        return stripped
    return URL_PATTERN.sub(lambda match: _strip_url_query_and_fragment(match.group(0)), value)


def redact_value(value: Any, field_name: str | None = None) -> Any:
    """Recursively redact secrets and URL query/fragment content."""

    if field_name and _is_secret_field(field_name):
        return REDACTED
    if isinstance(value, dict):
        return {str(key): redact_value(item, str(key)) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_url(value)
    return value


class RedactingJsonFormatter(logging.Formatter):
    """JSON formatter that redacts sensitive data before serialization."""

    _reserved_record_attrs = frozenset(logging.makeLogRecord({}).__dict__)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_value(record.getMessage()),
        }
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in self._reserved_record_attrs and not key.startswith("_")
        }
        if extras:
            payload.update(redact_value(extras))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingJsonFormatter())
    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level.upper())
