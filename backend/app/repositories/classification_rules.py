from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.classification import ClassificationRule


class ClassificationRuleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def active_rules(self) -> list[ClassificationRule]:
        return list(
            (
                await self.session.scalars(
                    select(ClassificationRule)
                    .where(ClassificationRule.is_active.is_(True))
                    .order_by(ClassificationRule.priority.asc(), ClassificationRule.id.asc())
                )
            ).all()
        )
