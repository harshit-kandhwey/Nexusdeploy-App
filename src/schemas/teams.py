from ..utils.validation import DESCRIPTION_MAX, TEAM_NAME_MAX
from . import BodySchema
from .fields import Text


class TeamCreate(BodySchema):
    name = Text(TEAM_NAME_MAX, required=True)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False, load_default="")


class TeamUpdate(BodySchema):
    """Load with partial=True: only the fields the body contains are validated and returned."""

    name = Text(TEAM_NAME_MAX)
    description = Text(DESCRIPTION_MAX, non_empty=False, allow_null=True, strip=False)
