import json
import logging

from app.core.logging import REDACTED, RedactingJsonFormatter, redact_value


def test_redact_value_removes_url_query_strings_and_fragments():
    assert (
        redact_value("https://example.com/path?token=abc&keep=1#frag") == "https://example.com/path"
    )
    assert (
        redact_value("visited https://example.com/path?token=abc&keep=1#frag")
        == "visited https://example.com/path"
    )


def test_redact_value_removes_secret_like_fields():
    payload = {
        "api_key": "secret-api-key",
        "nested": {"refresh_token": "secret-refresh-token", "safe": "domain-only"},
        "url": "https://example.com/page?code=secret&analytics=ok#fragment",
    }

    redacted = redact_value(payload)

    assert redacted["api_key"] == REDACTED
    assert redacted["nested"]["refresh_token"] == REDACTED
    assert redacted["nested"]["safe"] == "domain-only"
    assert redacted["url"] == "https://example.com/page"


def test_json_formatter_redacts_message_and_extra_fields():
    formatter = RedactingJsonFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="opened %s",
        args=("https://example.com/a?password=secret#frag",),
        exc_info=None,
    )
    record.api_key = "secret-api-key"
    record.callback_url = "https://example.com/callback?code=secret&state=ok"

    formatted = json.loads(formatter.format(record))

    assert formatted["message"] == "opened https://example.com/a"
    assert formatted["api_key"] == REDACTED
    assert formatted["callback_url"] == "https://example.com/callback"
    assert "secret" not in json.dumps(formatted)
