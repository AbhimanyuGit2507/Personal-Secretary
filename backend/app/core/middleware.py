from __future__ import annotations

from http import HTTPStatus
from typing import cast

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestSizeLimitMiddleware:
    """Reject requests whose advertised body exceeds the configured byte limit."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.max_bytes <= 0:
            await self.app(scope, receive, send)
            return

        content_length = _header_value(scope, b"content-length")
        if content_length is not None:
            try:
                request_bytes = int(content_length)
            except ValueError:
                request_bytes = 0
            if request_bytes > self.max_bytes:
                await _send_plain_text_response(
                    send,
                    status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    body=b"request body too large",
                )
                return

        bytes_seen = 0
        rejected = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal bytes_seen, rejected
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                if isinstance(body, bytes):
                    bytes_seen += len(body)
                if bytes_seen > self.max_bytes:
                    rejected = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            if not rejected:
                await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except ClientDisconnect:
            if not rejected:
                raise
        if rejected and not response_started:
            await _send_plain_text_response(
                send,
                status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                body=b"request body too large",
            )


def _header_value(scope: Scope, name: bytes) -> str | None:
    for header_name, header_value in scope.get("headers", []):
        if header_name.lower() == name:
            return cast(str, header_value.decode("latin-1"))
    return None


async def _send_plain_text_response(
    send: Send,
    *,
    status_code: HTTPStatus,
    body: bytes,
) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": int(status_code),
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
