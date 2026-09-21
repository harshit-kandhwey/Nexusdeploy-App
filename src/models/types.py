"""Timestamp column type and clock shared by the models."""

from datetime import datetime, timezone

from sqlalchemy.types import DateTime, TypeDecorator


def utcnow():
    """Now, as an aware UTC datetime (the standard library's naive utcnow is deprecated)."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """
    A timestamp that is always aware UTC in Python.

    PostgreSQL stores it as timestamptz. SQLite has no time zone type, so it keeps
    the UTC wall-clock time and the zone is put back when the value is read; without
    this the API would return a zone-less string on one database and an offset on
    the other. A naive datetime written to it is taken to be UTC.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
