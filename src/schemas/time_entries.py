from ..utils.validation import TIME_ENTRY_NOTE_MAX
from . import BodySchema
from .fields import Minutes, Text


class TimeEntryCreate(BodySchema):
    minutes = Minutes(required=True)
    note = Text(TIME_ENTRY_NOTE_MAX, non_empty=False, allow_null=True, strip=False, load_default=None)


class TimeEntryUpdate(BodySchema):
    """Load with partial=True: only the fields the body contains are validated and returned."""

    minutes = Minutes()
    note = Text(TIME_ENTRY_NOTE_MAX, non_empty=False, allow_null=True, strip=False)
