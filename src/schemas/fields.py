"""
Marshmallow fields that apply the validators in `utils/validation.py`.

Each field delegates to the existing validator, so a schema rejects exactly what the hand-written
checks rejected, with the same message, and the rule is defined once. A `null` is handed to the
validator (not refused by marshmallow) so it reports the same "must be a string" it always did.
"""

import re

from flask import current_app
from marshmallow import ValidationError as SchemaValidationError
from marshmallow import fields

from ..utils.validation import (
    ValidationError,
    parse_datetime,
    parse_int,
    validate_choice,
    validate_email,
    validate_labels,
    validate_minutes,
    validate_password,
    validate_text,
    validate_username,
)

MISSING = "Missing required field"
_ANY_CONTROL = re.compile("[\x00-\x1f\x7f]")


class _Field(fields.Field):
    default_error_messages = {"required": MISSING}

    def deserialize(self, value, attr=None, data=None, **kwargs):
        if value is None:
            return self._run(None, attr)
        return super().deserialize(value, attr, data, **kwargs)

    def _deserialize(self, value, attr, data, **kwargs):
        return self._run(value, attr)

    def _run(self, value, attr):
        try:
            return self._check(value, attr)
        except ValidationError as exc:
            raise SchemaValidationError(exc.message) from exc

    def _check(self, value, attr):
        raise NotImplementedError


class Text(_Field):
    """Free text. `non_empty` rejects blank text, `allow_null` accepts null, `strip` trims the stored value."""

    def __init__(self, max_length, non_empty=True, allow_null=False, strip=True, **kwargs):
        super().__init__(**kwargs)
        self.max_length, self.non_empty, self.allow_null, self.strip = max_length, non_empty, allow_null, strip

    def _check(self, value, attr):
        return validate_text(
            value, attr, self.max_length, required=self.non_empty, allow_null=self.allow_null, strip=self.strip
        )


class String(_Field):
    """Any string, unchanged. `message` replaces the default "<field> must be a string"."""

    def __init__(self, message=None, **kwargs):
        super().__init__(**kwargs)
        self.message = message

    def _check(self, value, attr):
        if not isinstance(value, str):
            raise ValidationError(self.message or f"{attr} must be a string")
        return value


class LoginText(_Field):
    """
    A credential typed at login: text without control characters, at most `max_length` characters, unchanged
    (not stripped). A value that cannot belong to an account is a 400 rather than a wrong credential, so it
    never reaches the database driver, a Redis key name or the audit log.
    """

    def __init__(self, max_length, **kwargs):
        super().__init__(**kwargs)
        self.max_length = max_length

    def _check(self, value, attr):
        if not isinstance(value, str):
            raise ValidationError("username and password must be strings")
        # Stricter than validate_text, which lets tab, newline and carriage return through for multi-line text:
        # no account has a name or a password with a line break in it, so a typed one is a mistake or a probe.
        if _ANY_CONTROL.search(value):
            raise ValidationError(f"{attr} must not contain control characters")
        return validate_text(value, attr, self.max_length, required=False, strip=False)


class Choice(_Field):
    def __init__(self, allowed, **kwargs):
        super().__init__(**kwargs)
        self.allowed = allowed

    def _check(self, value, attr):
        return validate_choice(value, self.allowed, attr)


class Email(_Field):
    def _check(self, value, attr):
        return validate_email(value)


class Username(_Field):
    def _check(self, value, attr):
        return validate_username(value)


class Password(_Field):
    """A password that meets the configured minimum length and bcrypt's 72-byte ceiling."""

    def _check(self, value, attr):
        return validate_password(value, current_app.config["MIN_PASSWORD_LENGTH"])


class Integer(_Field):
    """An integer (not a boolean, not a numeric string that is not an integer). `allow_null` accepts null."""

    def __init__(self, allow_null=False, **kwargs):
        super().__init__(**kwargs)
        self.allow_null = allow_null

    def _check(self, value, attr):
        if value is None and self.allow_null:
            return None
        return parse_int(value, attr)


class DateTime(_Field):
    """An ISO-8601 datetime, returned as aware UTC. `allow_null` accepts null."""

    def __init__(self, allow_null=False, **kwargs):
        super().__init__(**kwargs)
        self.allow_null = allow_null

    def _check(self, value, attr):
        if value is None and self.allow_null:
            return None
        return parse_datetime(value, attr)


class Boolean(_Field):
    """A JSON boolean. 0, 1 and "true" are refused."""

    def _check(self, value, attr):
        if not isinstance(value, bool):
            raise ValidationError(f"{attr} must be a boolean")
        return value


class Labels(_Field):
    """A list of short strings, trimmed, deduplicated case-insensitively, capped in count and length."""

    def _check(self, value, attr):
        return validate_labels(value, attr)


class Minutes(_Field):
    """A time entry's duration: a positive integer, capped at TIME_ENTRY_MINUTES_MAX."""

    def _check(self, value, attr):
        return validate_minutes(value, attr)
