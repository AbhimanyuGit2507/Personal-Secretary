from __future__ import annotations

import json
from pathlib import Path

from app.schemas.events import BrowserEventsRequest

EXTENSION_ROOT = Path(__file__).resolve().parents[2] / "extensions/chrome-behavior-tracker"


def test_manifest_allows_only_approved_permissions() -> None:
    manifest = json.loads((EXTENSION_ROOT / "manifest.json").read_text())

    assert sorted(manifest["permissions"]) == ["alarms", "idle", "storage", "tabs"]
    assert sorted(manifest["optional_host_permissions"]) == ["http://localhost:*/*", "https://*/*"]
    assert "host_permissions" not in manifest
    serialized = json.dumps(manifest)
    for forbidden in ["scripting", "clipboardRead", "debugger", "desktopCapture", "tabCapture"]:
        assert forbidden not in serialized


def test_extension_has_no_dom_capture_or_keylogging_code_paths() -> None:
    combined = "\n".join(path.read_text() for path in (EXTENSION_ROOT / "src").glob("*.js"))

    forbidden_tokens = [
        "document.body",
        "querySelectorAll",
        "addEventListener('keydown'",
        'addEventListener("keydown"',
        "clipboard",
        "captureVisibleTab",
        "executeScript",
    ]
    for token in forbidden_tokens:
        assert token not in combined


def test_extension_browser_event_payload_matches_backend_schema() -> None:
    payload = {
        "events": [
            {
                "external_event_id": "1:2025-01-01T00:00:00.000Z:2025-01-01T00:00:05.000Z:https://example.com/",
                "event_type": "active_tab",
                "started_at": "2025-01-01T00:00:00.000Z",
                "ended_at": "2025-01-01T00:00:05.000Z",
                "duration_seconds": 5,
                "title": "Example",
                "url": "https://example.com/",
                "domain": "example.com",
                "privacy_level": "metadata_only",
            }
        ]
    }

    request = BrowserEventsRequest.model_validate(payload)

    assert request.events[0].started_at.isoformat().startswith("2025-01-01T00:00:00")


def test_extension_long_url_event_id_contract() -> None:
    payload = {
        "events": [
            {
                "external_event_id": "7:2025-01-01T00:00:00.000Z:2025-01-01T00:00:05.000Z:12345678",
                "event_type": "active_tab",
                "started_at": "2025-01-01T00:00:00.000Z",
                "ended_at": "2025-01-01T00:00:05.000Z",
                "duration_seconds": 5,
                "title": "Long URL",
                "url": f"https://example.com/{'a' * 400}?token=%5BREDACTED%5D&keep=yes",
                "domain": "example.com",
                "privacy_level": "metadata_only",
            }
        ]
    }

    request = BrowserEventsRequest.model_validate(payload)

    assert len(request.events[0].external_event_id) <= 255
    assert request.events[0].url is not None
    assert "keep=yes" in request.events[0].url
