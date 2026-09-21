from ..utils.validation import COMMENT_MAX
from . import BodySchema
from .fields import Text


class CommentCreate(BodySchema):
    content = Text(COMMENT_MAX, required=True, strip=False)
