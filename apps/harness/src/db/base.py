from datetime import datetime
from enum import StrEnum
from typing import ClassVar, override

from pydantic import JsonValue
from sqlalchemy import DateTime, Dialect, Double, Text, TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase


class EnumText[E: StrEnum](TypeDecorator[E]):
    impl = Text
    """A plain text column, so a new member needs no migration"""

    cache_ok = True
    """Safe to cache: the enum is the only state and it never changes"""

    def __init__(self, enum: type[E]) -> None:
        """Stores the enum's members by value, checked against the enum on every write
        and read"""
        super().__init__()
        self.enum = enum

    @override
    def process_bind_param(self, value: E | None, dialect: Dialect) -> str | None:
        """The member's value"""
        return None if value is None else self.enum(value).value

    @override
    def process_result_value(self, value: str | None, dialect: Dialect) -> E | None:
        """The member the stored value names"""
        return None if value is None else self.enum(value)


class Base(DeclarativeBase):
    type_annotation_map: ClassVar = {
        str: Text,
        float: Double,
        datetime: DateTime(timezone=True),
        dict[str, JsonValue]: JSONB,
        list[dict[str, JsonValue]]: JSONB,
    }
    """The column type of each Python type SQLAlchemy would map to another one"""
