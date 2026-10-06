from ..models.api_key import SCOPES
from . import BodySchema
from .fields import Choice, Integer, Text

NAME_MAX = 100


class ApiKeyCreate(BodySchema):
    name = Text(NAME_MAX, required=True)
    scope = Choice(SCOPES, load_default="read")
    # Optional: days until the key expires. The default and the maximum come from config (route).
    expires_in_days = Integer(load_default=None)
