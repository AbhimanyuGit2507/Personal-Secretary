from __future__ import annotations

from sqlalchemy import Boolean, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.models._types import enum_type
from app.models.enums import ActivityCategory, RuleType


class ClassificationRule(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "classification_rules"

    rule_type: Mapped[RuleType] = mapped_column(enum_type(RuleType, "rule_type"), nullable=False)
    pattern: Mapped[str] = mapped_column(String(512), nullable=False)
    category: Mapped[ActivityCategory] = mapped_column(
        enum_type(ActivityCategory, "activity_category"), nullable=False
    )
    topic: Mapped[str | None] = mapped_column(String(255))
    productivity_score: Mapped[int | None] = mapped_column(Integer)
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
