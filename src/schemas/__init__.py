"""
Request-body schemas.

A schema declares the fields an endpoint accepts and how each is validated. `load_body` reads the
JSON body, applies a schema and returns the clean values, or raises `ValidationError`, which the
app turns into a 400. Fields not in the schema are ignored.
"""

from flask import request
from marshmallow import EXCLUDE, Schema
from marshmallow import ValidationError as SchemaValidationError

from ..utils.validation import ValidationError, get_json_body
from .fields import MISSING


class BodySchema(Schema):
    class Meta:
        unknown = EXCLUDE


def load_body(schema, partial=False):
    """
    Validate the request's JSON body against `schema` (a BodySchema subclass) and return the values.

    `partial` skips the fields the body does not contain instead of requiring them (for updates).
    A body that is not a JSON object is refused. Raises ValidationError.
    """
    data = get_json_body(request, required=True)
    try:
        return schema().load(data, partial=partial)
    except SchemaValidationError as exc:
        raise _describe(exc.messages) from exc


def _describe(messages):
    """
    One client-facing message, plus a per-field map. Missing fields are reported together, first,
    as they always were; otherwise the message is the first failing field's.
    """
    errors = {field: (msgs[0] if isinstance(msgs, list) else str(msgs)) for field, msgs in messages.items()}
    missing = [field for field, msg in errors.items() if msg == MISSING]
    if missing:
        message = f'Missing required fields: {", ".join(missing)}'
    else:
        message = next(iter(errors.values()))
    return ValidationError(message, errors=errors)
