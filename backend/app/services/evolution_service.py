from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.encryption import (
    AssociatedData,
    FieldEncryptor,
    canonical_json_sha256,
)
from app.core.encryption import (
    encryptor_from_settings as core_encryptor_from_settings,
)
from app.core.security import utc_now
from app.models.communication import OutboxMessage
from app.models.enums import (
    MessageDirection,
    OutboxChannel,
    OutboxStatus,
    PrivacyLevel,
    ProcessingStatus,
    SourceType,
)
from app.repositories.whatsapp import (
    OutboxMessageRepository,
    RawEventRepository,
    WhatsAppIdentityRepository,
    WhatsAppMessageRepository,
)
from app.services.queue_outbox_service import QueueOutboxService

_RETRY_BASE_SECONDS = 60
_UNKNOWN_RETRY_SECONDS = 10 * 60
_MAX_SEND_ATTEMPTS = 5
_PHONE_RE = re.compile(r"\d+")
_ACTIVITY_PREFIXES = (
    "started ",
    "starting ",
    "studying ",
    "working on ",
    "going to ",
    "finished ",
    "done with ",
    "sleeping now",
    "woke up",
    "at gym",
)
_QUESTION_PREFIXES = (
    "what should",
    "show ",
    "how productive",
    "what topics",
    "am i",
    "did i",
    "what did i",
)
_GOAL_TERMS = ("learn ", "exam on ", " deadline ", "complete ")


class EvolutionPayloadError(ValueError):
    """Inbound Evolution webhook payload is syntactically valid but unsupported."""


class EvolutionSendConfigurationError(ValueError):
    """Evolution outbound client is missing required configuration."""


@dataclass(frozen=True)
class EvolutionInboundMessage:
    evolution_message_id: str
    sender_phone: str
    body: str
    message_type: str
    occurred_at: datetime
    raw_payload: dict[str, Any]
    instance: str | None = None
    from_me: bool = False


@dataclass(frozen=True)
class EvolutionWebhookIngestResult:
    accepted: bool
    duplicate: bool = False
    mapped: bool = True
    whatsapp_message_id: uuid.UUID | None = None
    raw_event_id: uuid.UUID | None = None


@dataclass(frozen=True)
class EvolutionSendResult:
    accepted: bool
    provider_message_id: str | None = None
    retryable: bool = False
    unknown: bool = False
    error: str | None = None

    @classmethod
    def success(cls, provider_message_id: str | None) -> EvolutionSendResult:
        return cls(accepted=True, provider_message_id=provider_message_id)

    @classmethod
    def retryable_failure(cls, error: str) -> EvolutionSendResult:
        return cls(accepted=False, retryable=True, error=error)

    @classmethod
    def permanent_failure(cls, error: str) -> EvolutionSendResult:
        return cls(accepted=False, retryable=False, error=error)

    @classmethod
    def unknown_after_send(cls, error: str | None = None) -> EvolutionSendResult:
        return cls(
            accepted=False,
            retryable=True,
            unknown=True,
            error=error or "unknown_after_send",
        )


def field_encryptor_from_settings(settings: Settings) -> FieldEncryptor:
    return core_encryptor_from_settings(settings)


def normalize_whatsapp_phone(value: str) -> str:
    """Convert Evolution JIDs/phone-ish values into a stable E.164-like key."""

    base = value.split("@", 1)[0].split(":", 1)[0].strip()
    if base.startswith("+"):
        digits = "".join(_PHONE_RE.findall(base))
        return f"+{digits}" if digits else base
    digits = "".join(_PHONE_RE.findall(base))
    if not digits:
        raise EvolutionPayloadError("sender phone missing")
    return f"+{digits}"


def _first_present(mapping: dict[str, Any], paths: tuple[tuple[str, ...], ...]) -> Any:
    for path in paths:
        current: Any = mapping
        for key in path:
            if not isinstance(current, dict) or key not in current:
                break
            current = current[key]
        else:
            if current is not None:
                return current
    return None


def _parse_occurred_at(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        # Evolution normally sends seconds. Tolerate millisecond timestamps too.
        timestamp = float(value) / 1000 if value > 10_000_000_000 else float(value)
        return datetime.fromtimestamp(timestamp, tz=UTC)
    if isinstance(value, str) and value:
        try:
            if value.isdigit():
                return _parse_occurred_at(int(value))
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return utc_now()
    return utc_now()


def _extract_text_and_type(message: dict[str, Any]) -> tuple[str, str]:
    if isinstance(message.get("conversation"), str):
        return message["conversation"], "conversation"
    extended = message.get("extendedTextMessage")
    if isinstance(extended, dict) and isinstance(extended.get("text"), str):
        return extended["text"], "extendedTextMessage"
    for key in ("text", "body", "caption"):
        if isinstance(message.get(key), str):
            return message[key], key
    for key, value in message.items():
        if isinstance(value, dict):
            if isinstance(value.get("text"), str):
                return value["text"], key
            if isinstance(value.get("caption"), str):
                return value["caption"], key
    return "", next(iter(message.keys()), "unknown") if message else "unknown"


def parse_evolution_inbound(payload: dict[str, Any]) -> EvolutionInboundMessage:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        raise EvolutionPayloadError("payload data missing")

    key = data.get("key") if isinstance(data.get("key"), dict) else {}
    evolution_message_id = _first_present(
        data,
        (("key", "id"), ("id",), ("messageId",), ("message", "id")),
    )
    if not evolution_message_id:
        raise EvolutionPayloadError("message id missing")

    sender = _first_present(
        data,
        (
            ("key", "remoteJid"),
            ("remoteJid",),
            ("sender",),
            ("from",),
            ("participant",),
        ),
    )
    if not sender and isinstance(key, dict):
        sender = key.get("participant")
    if not sender:
        raise EvolutionPayloadError("sender missing")

    raw_message = data.get("message")
    message = raw_message if isinstance(raw_message, dict) else data
    body, message_type = _extract_text_and_type(message)
    from_me = bool(_first_present(data, (("key", "fromMe"), ("fromMe",))))
    occurred_at = _parse_occurred_at(
        _first_present(data, (("messageTimestamp",), ("timestamp",), ("date_time",), ("datetime",)))
    )
    return EvolutionInboundMessage(
        evolution_message_id=str(evolution_message_id),
        sender_phone=normalize_whatsapp_phone(str(sender)),
        body=body,
        message_type=message_type,
        occurred_at=occurred_at,
        raw_payload=payload,
        instance=str(payload.get("instance") or payload.get("instanceName") or "") or None,
        from_me=from_me,
    )


def candidate_kind(body: str) -> str:
    normalized = body.strip().lower()
    if not normalized:
        return "empty"
    if normalized.endswith("?") or normalized.startswith(_QUESTION_PREFIXES):
        return "question_candidate"
    if any(term in f" {normalized} " for term in _GOAL_TERMS) or " by " in normalized:
        return "goal_candidate"
    if normalized.startswith(_ACTIVITY_PREFIXES):
        return "activity_candidate"
    # Persist English-ish text for Task 8 to mark as llm_pending rather than losing it.
    return "llm_pending_candidate"


def _ad(
    table: str,
    column: str,
    *,
    user_id: uuid.UUID,
    row_id: uuid.UUID | None = None,
) -> AssociatedData:
    return AssociatedData(
        table_name=table,
        column_name=column,
        user_id=str(user_id),
        row_id=str(row_id) if row_id else None,
    )


class EvolutionWebhookService:
    def __init__(
        self,
        *,
        session: AsyncSession,
        encryptor: FieldEncryptor,
        queue_service: QueueOutboxService | None = None,
    ) -> None:
        self.session = session
        self.encryptor = encryptor
        self.queue_service = queue_service or QueueOutboxService()
        self.messages = WhatsAppMessageRepository(session)
        self.identities = WhatsAppIdentityRepository(session)
        self.raw_events = RawEventRepository(session)

    async def ingest_payload(self, payload: dict[str, Any]) -> EvolutionWebhookIngestResult:
        inbound = parse_evolution_inbound(payload)
        if inbound.from_me:
            return EvolutionWebhookIngestResult(accepted=True, mapped=False)

        existing = await self.messages.get_by_evolution_message_id(inbound.evolution_message_id)
        if existing is not None:
            return EvolutionWebhookIngestResult(
                accepted=True,
                duplicate=True,
                whatsapp_message_id=existing.id,
            )

        source = await self._resolve_source_for_inbound(inbound)
        if source is None:
            return EvolutionWebhookIngestResult(accepted=True, mapped=False)

        message = await self._create_whatsapp_message(inbound, source)
        raw_event_id = await self._create_raw_event_from_message(inbound, source)

        return EvolutionWebhookIngestResult(
            accepted=True,
            whatsapp_message_id=message.id,
            raw_event_id=raw_event_id,
        )

    async def _resolve_source_for_inbound(self, inbound: EvolutionInboundMessage) -> Any | None:
        source = await self.identities.find_active_whatsapp_source(inbound.sender_phone)
        if source is not None:
            return source
        user = await self.identities.find_user_by_phone(inbound.sender_phone)
        if user is None:
            return None
        return await self.identities.get_or_create_whatsapp_source(
            user_id=user.id,
            external_id=inbound.sender_phone,
            display_name=inbound.instance,
        )

    async def _create_whatsapp_message(
        self, inbound: EvolutionInboundMessage, source: Any
    ) -> Any:
        whatsapp_id = uuid.uuid4()
        body_encrypted = self.encryptor.encrypt(
            inbound.body,
            _ad("whatsapp_messages", "body_encrypted", user_id=source.user_id, row_id=whatsapp_id),
        )
        raw_payload_encrypted = self.encryptor.encrypt(
            json.dumps(
                inbound.raw_payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
            _ad(
                "whatsapp_messages",
                "raw_payload_encrypted",
                user_id=source.user_id,
                row_id=whatsapp_id,
            ),
        )
        return await self.messages.create(
            id=whatsapp_id,
            user_id=source.user_id,
            source_id=source.id,
            evolution_message_id=inbound.evolution_message_id,
            direction=MessageDirection.INBOUND,
            message_type=inbound.message_type,
            body_encrypted=body_encrypted,
            sent_at=inbound.occurred_at,
            delivery_status="received",
            raw_payload_encrypted=raw_payload_encrypted,
        )

    async def _create_raw_event_from_message(
        self, inbound: EvolutionInboundMessage, source: Any
    ) -> uuid.UUID | None:
        if not inbound.body.strip():
            return None
        external_event_id = f"whatsapp:{inbound.evolution_message_id}"
        existing_raw = await self.raw_events.get_by_source_external_id(
            source_id=source.id,
            external_event_id=external_event_id,
        )
        if existing_raw is not None:
            return existing_raw.id

        raw_event_id = uuid.uuid4()
        raw_payload = {
            "provider": "evolution",
            "message_id": inbound.evolution_message_id,
            "sender": inbound.sender_phone,
            "body": inbound.body,
            "candidate_kind": candidate_kind(inbound.body),
            "message_type": inbound.message_type,
            "occurred_at": inbound.occurred_at.isoformat(),
        }
        encrypted = self.encryptor.encrypt(
            json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
            _ad("raw_events", "payload_encrypted", user_id=source.user_id, row_id=raw_event_id),
        )
        raw_event = await self.raw_events.create(
            id=raw_event_id,
            user_id=source.user_id,
            source_id=source.id,
            source_type=SourceType.WHATSAPP,
            external_event_id=external_event_id,
            event_type=raw_payload["candidate_kind"],
            occurred_at=inbound.occurred_at,
            received_at=utc_now(),
            payload_encrypted=encrypted,
            payload_sha256=canonical_json_sha256(raw_payload),
            confidence=None,
            privacy_level=PrivacyLevel.MANUAL_USER_TEXT,
            processing_status=ProcessingStatus.PENDING,
        )
        await self.queue_service.enqueue_raw_event(self.session, raw_event.id)
        return raw_event.id


class EvolutionClient:
    def __init__(
        self,
        *,
        base_url: str | None,
        instance: str | None,
        api_key: str | None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.instance = instance or ""
        self.api_key = api_key or ""
        self.timeout_seconds = timeout_seconds

    async def send_text(
        self,
        *,
        to: str,
        body: str,
        idempotency_key: str | None = None,
    ) -> EvolutionSendResult:
        if not self.base_url or not self.instance or not self.api_key:
            raise EvolutionSendConfigurationError(
                "Evolution API outbound settings are not configured"
            )
        payload: dict[str, Any] = {
            "number": normalize_whatsapp_phone(to).lstrip("+"),
            "text": body,
        }
        if idempotency_key:
            # Evolution installations vary; include conservative provider references where accepted.
            payload["reference"] = idempotency_key
            payload["idempotencyKey"] = idempotency_key
        url = f"{self.base_url}/message/sendText/{self.instance}"
        return await asyncio.to_thread(self._post_json, url, payload)

    def _post_json(self, url: str, payload: dict[str, Any]) -> EvolutionSendResult:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "apikey": self.api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                body = response.read().decode("utf-8")
                parsed = json.loads(body) if body else {}
                provider_id = _extract_provider_message_id(parsed)
                return EvolutionSendResult.success(provider_id)
        except urllib.error.HTTPError as exc:
            if exc.code in {400, 401, 403, 404, 422}:
                return EvolutionSendResult.permanent_failure(f"HTTP {exc.code}")
            return EvolutionSendResult.retryable_failure(f"HTTP {exc.code}")
        except TimeoutError:
            # A timeout can occur after the provider accepted bytes; retry via idempotency key only.
            return EvolutionSendResult.unknown_after_send("TimeoutError")
        except OSError as exc:
            return EvolutionSendResult.retryable_failure(exc.__class__.__name__)


class EvolutionOutboxSender:
    def __init__(
        self,
        *,
        session: AsyncSession,
        client: EvolutionClient,
        encryptor: FieldEncryptor,
        max_attempts: int = _MAX_SEND_ATTEMPTS,
    ) -> None:
        self.session = session
        self.client = client
        self.encryptor = encryptor
        self.max_attempts = max_attempts
        self.outbox = OutboxMessageRepository(session)

    async def send_message(self, message_id: uuid.UUID | str) -> OutboxMessage | None:
        message = await self.outbox.get(message_id)
        if message is None:
            return None
        if message.channel != OutboxChannel.WHATSAPP:
            raise ValueError("outbox message is not a WhatsApp message")
        if message.status == OutboxStatus.SENT or message.provider_message_id:
            return message
        if message.status == OutboxStatus.FAILED:
            return message

        now = utc_now()
        idempotency_key = message.provider_idempotency_key or str(message.id)
        message.provider_idempotency_key = idempotency_key
        message.status = OutboxStatus.SENDING
        message.last_attempt_at = now
        message.attempt_count += 1
        await self.session.flush()

        plaintext = self.encryptor.decrypt_text(
            message.body_encrypted,
            _ad("outbox_messages", "body_encrypted", user_id=message.user_id, row_id=message.id),
        )
        result = await self.client.send_text(
            to=message.recipient,
            body=plaintext,
            idempotency_key=idempotency_key,
        )
        try:
            await self._persist_send_result(message, result)
        except SQLAlchemyError:
            # The provider may have accepted the send, but durable status update
            # failed. Best effort: retry only with the same provider reference.
            message.status = OutboxStatus.UNKNOWN_AFTER_SEND
            message.next_attempt_at = utc_now() + timedelta(seconds=_UNKNOWN_RETRY_SECONDS)
            message.last_error = "status_persist_failed_after_send"
            await self.session.flush()
            raise
        return message

    async def _persist_send_result(
        self, message: OutboxMessage, result: EvolutionSendResult
    ) -> None:
        if result.accepted:
            message.status = OutboxStatus.SENT
            message.provider_message_id = result.provider_message_id
            message.next_attempt_at = None
            message.last_error = None
        elif result.unknown:
            message.status = OutboxStatus.UNKNOWN_AFTER_SEND
            message.next_attempt_at = utc_now() + timedelta(seconds=_UNKNOWN_RETRY_SECONDS)
            message.last_error = (result.error or "unknown_after_send")[:1000]
        elif result.retryable and message.attempt_count < self.max_attempts:
            message.status = OutboxStatus.QUEUED
            delay = _RETRY_BASE_SECONDS * (2 ** max(message.attempt_count - 1, 0))
            message.next_attempt_at = utc_now() + timedelta(seconds=delay)
            message.last_error = (result.error or "retryable_send_failure")[:1000]
        else:
            message.status = OutboxStatus.FAILED
            message.next_attempt_at = None
            message.last_error = (result.error or "send_failed")[:1000]
        await self.session.flush()


def _extract_provider_message_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    value = _first_present(
        payload,
        (
            ("key", "id"),
            ("message", "key", "id"),
            ("data", "key", "id"),
            ("id",),
            ("messageId",),
        ),
    )
    return str(value) if value is not None else None
