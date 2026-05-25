from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.communication import OutboxMessage, WhatsAppMessage
from app.models.enums import MessageDirection, OutboxChannel, OutboxStatus, SourceType
from app.models.events import RawEvent
from app.models.user import User, UserSource


class WhatsAppMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_evolution_message_id(
        self, evolution_message_id: str
    ) -> WhatsAppMessage | None:
        result = await self.session.execute(
            select(WhatsAppMessage).where(
                WhatsAppMessage.evolution_message_id == evolution_message_id
            )
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        source_id: uuid.UUID,
        evolution_message_id: str,
        direction: MessageDirection,
        message_type: str,
        body_encrypted: bytes | None,
        sent_at: datetime,
        delivery_status: str | None = None,
        raw_payload_encrypted: bytes | None = None,
        id: uuid.UUID | None = None,
    ) -> WhatsAppMessage:
        message = WhatsAppMessage(
            id=id,
            user_id=user_id,
            source_id=source_id,
            evolution_message_id=evolution_message_id,
            direction=direction,
            message_type=message_type,
            body_encrypted=body_encrypted,
            sent_at=sent_at,
            delivery_status=delivery_status,
            raw_payload_encrypted=raw_payload_encrypted,
        )
        self.session.add(message)
        await self.session.flush()
        return message


class WhatsAppIdentityRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_user_by_phone(self, phone_e164: str) -> User | None:
        result = await self.session.execute(
            select(User).where(User.phone_e164 == phone_e164, User.is_active.is_(True))
        )
        return result.scalar_one_or_none()

    async def find_active_whatsapp_source(self, external_id: str) -> UserSource | None:
        result = await self.session.execute(
            select(UserSource).where(
                UserSource.source_type == SourceType.WHATSAPP,
                UserSource.external_id == external_id,
                UserSource.is_active.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def get_or_create_whatsapp_source(
        self,
        *,
        user_id: uuid.UUID,
        external_id: str,
        display_name: str | None = None,
    ) -> UserSource:
        source = await self.find_active_whatsapp_source(external_id)
        if source is not None and source.user_id == user_id:
            return source
        source = UserSource(
            user_id=user_id,
            source_type=SourceType.WHATSAPP,
            external_id=external_id,
            display_name=display_name,
            is_active=True,
        )
        self.session.add(source)
        await self.session.flush()
        return source


class RawEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_source_external_id(
        self, *, source_id: uuid.UUID, external_event_id: str
    ) -> RawEvent | None:
        result = await self.session.execute(
            select(RawEvent).where(
                RawEvent.source_id == source_id,
                RawEvent.external_event_id == external_event_id,
            )
        )
        return result.scalar_one_or_none()

    async def create(self, **kwargs: Any) -> RawEvent:
        raw_event = RawEvent(**kwargs)
        self.session.add(raw_event)
        await self.session.flush()
        return raw_event


class OutboxMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, message_id: uuid.UUID | str) -> OutboxMessage | None:
        return await self.session.get(OutboxMessage, uuid.UUID(str(message_id)))

    async def create_queued_whatsapp(
        self,
        *,
        user_id: uuid.UUID,
        recipient: str,
        body_encrypted: bytes,
        template_key: str | None = None,
    ) -> OutboxMessage:
        message = OutboxMessage(
            user_id=user_id,
            channel=OutboxChannel.WHATSAPP,
            recipient=recipient,
            template_key=template_key,
            body_encrypted=body_encrypted,
            status=OutboxStatus.QUEUED,
        )
        self.session.add(message)
        await self.session.flush()
        return message
