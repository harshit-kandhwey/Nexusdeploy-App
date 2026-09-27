from ..models.api_key import SCOPES
from . import BodySchema
from .fields import Choice, Text

NAME_MAX = 100


class ApiKeyCreate(BodySchema):
    name = Text(NAME_MAX, required=True)
    scope = Choice(SCOPES, load_default="read")
