"""Helpers describing how domain values map onto SQLAlchemy columns."""

from enum import StrEnum


def enum_column_values(enum_type: type[StrEnum]) -> list[str]:
    """Return StrEnum values for SQLAlchemy ``Enum(values_callable=...)`` (persist values, not names)."""
    return [member.value for member in enum_type]
