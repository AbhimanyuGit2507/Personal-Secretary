from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.core.encryption import canonical_json_sha256, sha256_text
from app.core.privacy import redact_credential_url_params
from app.models.enums import ImportType

MAX_DEFAULT_IMPORT_BYTES = 25 * 1024 * 1024
MAX_DEFAULT_IMPORT_ROWS = 50_000
GOOGLE_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


class UnsupportedImportFormatError(ValueError):
    """Raised when an upload does not match one of the explicit import schemas."""

    error_code = "unsupported_import_format"


class ImportLimitExceededError(ValueError):
    """Raised when an import exceeds configured safety limits."""

    error_code = "import_limit_exceeded"


@dataclass(frozen=True)
class ParsedHistoryEvent:
    import_type: ImportType
    occurred_at: datetime
    title: str
    url: str | None
    header: str | None
    products: tuple[str, ...]
    payload: dict[str, Any]
    external_event_id: str


@dataclass(frozen=True)
class ParsedHistoryImport:
    import_type: ImportType
    events: tuple[ParsedHistoryEvent, ...]


def parse_google_history_upload(
    data: bytes,
    *,
    filename: str,
    max_bytes: int = MAX_DEFAULT_IMPORT_BYTES,
    max_rows: int = MAX_DEFAULT_IMPORT_ROWS,
) -> ParsedHistoryImport:
    if len(data) > max_bytes:
        raise ImportLimitExceededError("uploaded import file exceeds the configured size limit")
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "csv":
        return _parse_csv(data, max_rows=max_rows)
    if suffix == "json":
        return _parse_json(data, max_rows=max_rows)
    raise UnsupportedImportFormatError("unsupported import file extension")


def canonicalize_import_url(url: str | None) -> str | None:
    if not url:
        return None
    candidate = redact_credential_url_params(str(url).strip())
    parts = urlsplit(candidate)
    if not parts.scheme or not parts.netloc:
        return candidate or None
    hostname = (parts.hostname or "").lower()
    netloc = hostname
    if parts.port is not None:
        netloc = f"{hostname}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "", parts.query, ""))


def deterministic_external_event_id(
    *, import_type: ImportType, occurred_at: datetime, url: str | None, title: str
) -> str:
    normalized_time = occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    normalized_url = canonicalize_import_url(url) or ""
    normalized_title = " ".join(title.strip().split()).casefold()
    return sha256_text(f"{import_type.value}|{normalized_time}|{normalized_url}|{normalized_title}")


def _parse_json(data: bytes, *, max_rows: int) -> ParsedHistoryImport:
    try:
        document = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnsupportedImportFormatError("invalid JSON import file") from exc

    entries = _json_entries(document)
    if not entries:
        raise UnsupportedImportFormatError("JSON import file did not contain supported entries")

    import_type = _detect_json_import_type(entries[0])
    events: list[ParsedHistoryEvent] = []
    for entry in _limited(entries, max_rows=max_rows):
        if not isinstance(entry, dict):
            raise UnsupportedImportFormatError("JSON import entries must be objects")
        events.append(_event_from_json_entry(entry, import_type=import_type))
    return ParsedHistoryImport(import_type=import_type, events=tuple(events))


def _json_entries(document: Any) -> list[Any]:
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        for key in ("Browser History", "browser_history", "history", "items", "entries"):
            value = document.get(key)
            if isinstance(value, list):
                return value
    return []


def _detect_json_import_type(entry: Any) -> ImportType:
    if not isinstance(entry, dict):
        raise UnsupportedImportFormatError("JSON import entries must be objects")
    keys = set(entry)
    if {"time_usec", "url", "title"} <= keys:
        return ImportType.GOOGLE_CHROME_HISTORY_JSON
    if {"time", "title", "titleUrl"} <= keys and "youtube" in str(
        entry.get("titleUrl", "")
    ).lower():
        return ImportType.GOOGLE_YOUTUBE_HISTORY_JSON
    if {"time", "title"} <= keys and ("titleUrl" in keys or "header" in keys or "products" in keys):
        return ImportType.GOOGLE_MY_ACTIVITY_JSON
    raise UnsupportedImportFormatError("JSON import file did not match a supported Google schema")


def _event_from_json_entry(entry: dict[str, Any], *, import_type: ImportType) -> ParsedHistoryEvent:
    if import_type == ImportType.GOOGLE_CHROME_HISTORY_JSON:
        occurred_at = _parse_chrome_time_usec(entry.get("time_usec"))
        title = _required_text(entry.get("title"), "title")
        url = canonicalize_import_url(_required_text(entry.get("url"), "url"))
        header = None
        products: tuple[str, ...] = ()
    else:
        occurred_at = _parse_iso_datetime(_required_text(entry.get("time"), "time"))
        title = _required_text(entry.get("title"), "title")
        url = canonicalize_import_url(_optional_text(entry.get("titleUrl")))
        header = _optional_text(entry.get("header"))
        products = _normalize_products(entry.get("products"))

    return _build_history_event(import_type, occurred_at, title, url, header, products)


def _parse_csv(data: bytes, *, max_rows: int) -> ParsedHistoryImport:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnsupportedImportFormatError("CSV import file must be UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    fieldnames = {name.strip() for name in (reader.fieldnames or [])}
    if not {"time", "title", "url"} <= fieldnames:
        raise UnsupportedImportFormatError("CSV import file must contain time,title,url columns")

    events: list[ParsedHistoryEvent] = []
    for row in _limited(reader, max_rows=max_rows):
        normalized = {str(key).strip(): value for key, value in row.items()}
        occurred_at = _parse_iso_datetime(_required_text(normalized.get("time"), "time"))
        title = _required_text(normalized.get("title"), "title")
        url = canonicalize_import_url(_required_text(normalized.get("url"), "url"))
        header = _optional_text(normalized.get("header"))
        products = _normalize_products(normalized.get("products"))
        events.append(
            _build_history_event(
                ImportType.GOOGLE_HISTORY_CSV, occurred_at, title, url, header, products
            )
        )
    if not events:
        raise UnsupportedImportFormatError("CSV import file did not contain any rows")
    return ParsedHistoryImport(import_type=ImportType.GOOGLE_HISTORY_CSV, events=tuple(events))


def _limited(values: Iterable[Any], *, max_rows: int) -> Iterable[Any]:
    for index, value in enumerate(values, start=1):
        if index > max_rows:
            raise ImportLimitExceededError("uploaded import file exceeds the configured row limit")
        yield value


def _build_history_event(
    import_type: ImportType,
    occurred_at: datetime,
    title: str,
    url: str | None,
    header: str | None,
    products: tuple[str, ...],
) -> ParsedHistoryEvent:
    payload = {
        "import_type": import_type.value,
        "time": occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "title": title,
        "url": url,
        "header": header,
        "products": list(products),
    }
    return ParsedHistoryEvent(
        import_type=import_type,
        occurred_at=occurred_at,
        title=title,
        url=url,
        header=header,
        products=products,
        payload=payload,
        external_event_id=deterministic_external_event_id(
            import_type=import_type, occurred_at=occurred_at, url=url, title=title
        ),
    )


def _parse_iso_datetime(value: str) -> datetime:
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = f"{candidate[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise UnsupportedImportFormatError("time value must be ISO-8601") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_chrome_time_usec(value: Any) -> datetime:
    try:
        micros = int(value)
    except (TypeError, ValueError) as exc:
        raise UnsupportedImportFormatError("time_usec value must be an integer") from exc
    return GOOGLE_EPOCH + timedelta(microseconds=micros)


def _required_text(value: Any, field_name: str) -> str:
    text = _optional_text(value)
    if text is None:
        raise UnsupportedImportFormatError(f"{field_name} is required")
    return text


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_products(value: Any) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(";") if part.strip())
    if isinstance(value, list):
        return tuple(str(part).strip() for part in value if str(part).strip())
    return (str(value).strip(),) if str(value).strip() else ()


def payload_sha256(payload: dict[str, Any]) -> str:
    return canonical_json_sha256(payload)
