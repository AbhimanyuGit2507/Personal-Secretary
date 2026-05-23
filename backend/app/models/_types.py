"""Shared SQLAlchemy type helpers."""

from __future__ import annotations

from sqlalchemy import Enum


def enum_type(enum_cls: type, name: str) -> Enum:
    return Enum(
        enum_cls,
        name=name,
        native_enum=True,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
    )
