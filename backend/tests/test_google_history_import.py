from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.models.enums import ImportType
from app.services.google_history_service import (
    UnsupportedImportFormatError,
    canonicalize_import_url,
    deterministic_external_event_id,
    parse_google_history_upload,
)


def test_google_my_activity_json_parsing_and_redaction() -> None:
    payload = [
        {
            "time": "2025-01-02T03:04:05Z",
            "title": "Visited Example",
            "titleUrl": "https://Example.com/path?token=secret&keep=yes#fragment",
            "header": "Chrome",
            "products": ["Search"],
        }
    ]

    parsed = parse_google_history_upload(json.dumps(payload).encode(), filename="My Activity.json")

    assert parsed.import_type == ImportType.GOOGLE_MY_ACTIVITY_JSON
    assert parsed.events[0].url == "https://example.com/path?token=%5BREDACTED%5D&keep=yes"
    assert parsed.events[0].occurred_at == datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)


def test_chrome_browser_history_json_parsing() -> None:
    payload = {
        "Browser History": [
            {"time_usec": "13217472000000000", "url": "https://github.com/", "title": "GitHub"}
        ]
    }

    parsed = parse_google_history_upload(
        json.dumps(payload).encode(), filename="BrowserHistory.json"
    )

    assert parsed.import_type == ImportType.GOOGLE_CHROME_HISTORY_JSON
    assert parsed.events[0].title == "GitHub"
    assert parsed.events[0].url == "https://github.com/"


def test_youtube_watch_history_json_parsing() -> None:
    payload = [
        {
            "time": "2025-01-02T00:00:00Z",
            "title": "Watched ML",
            "titleUrl": "https://www.youtube.com/watch?v=abc",
        }
    ]

    parsed = parse_google_history_upload(
        json.dumps(payload).encode(), filename="watch-history.json"
    )

    assert parsed.import_type == ImportType.GOOGLE_YOUTUBE_HISTORY_JSON
    assert parsed.events[0].products == ()


def test_normalized_csv_parsing() -> None:
    csv_data = (
        "time,title,url,header,products\n"
        "2025-01-02T00:00:00Z,Docs,https://docs.python.org,Docs,study;python\n"
    )

    parsed = parse_google_history_upload(csv_data.encode(), filename="history.csv")

    assert parsed.import_type == ImportType.GOOGLE_HISTORY_CSV
    assert parsed.events[0].products == ("study", "python")


def test_duplicate_uploads_have_deterministic_external_event_ids() -> None:
    kwargs = {
        "import_type": ImportType.GOOGLE_HISTORY_CSV,
        "occurred_at": datetime(2025, 1, 2, tzinfo=UTC),
        "url": "https://example.com/path?keep=yes&token=one#drop",
        "title": "  Example   Title ",
    }

    first = deterministic_external_event_id(**kwargs)
    second = deterministic_external_event_id(
        **{**kwargs, "url": canonicalize_import_url(kwargs["url"])}
    )

    assert first == second


def test_unsupported_files_return_supported_error_code() -> None:
    with pytest.raises(UnsupportedImportFormatError) as exc_info:
        parse_google_history_upload(b"not supported", filename="history.txt")

    assert exc_info.value.error_code == "unsupported_import_format"
