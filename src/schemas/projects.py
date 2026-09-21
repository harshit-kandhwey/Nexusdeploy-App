from ..utils.validation import DESCRIPTION_MAX, PROJECT_NAME_MAX, PROJECT_STATUSES
from . import BodySchema
from .fields import Choice, Integer, Text


class ProjectCreate(BodySchema):
    name = Text(PROJECT_NAME_MAX, required=True)
    team_id = Integer(required=True)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False, load_default="")


class ProjectUpdate(BodySchema):
    """Load with partial=True: only the fields the body contains are validated and returned."""

    name = Text(PROJECT_NAME_MAX)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False)
    status = Choice(PROJECT_STATUSES)
