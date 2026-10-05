from ..utils.validation import FULL_NAME_MAX, USER_ROLES
from . import BodySchema
from .fields import Boolean, Choice, Integer, Password, String, Text


class UserUpdate(BodySchema):
    """What any user may change about themselves. Load with partial=True."""

    password = Password()
    # Proves a self password change; checked against the stored hash, so it takes any string.
    current_password = String()
    full_name = Text(FULL_NAME_MAX, non_empty=False, allow_null=True)
    notify_email_on_assignment = Boolean()
    notify_email_on_comment = Boolean()
    notify_email_on_due_soon = Boolean()
    notify_email_on_overdue = Boolean()
    notify_email_on_mention = Boolean()


class AdminUserUpdate(UserUpdate):
    """What an admin may also change. Loaded instead of UserUpdate only for an admin caller."""

    role = Choice(USER_ROLES)
    is_active = Boolean()
    team_id = Integer(allow_null=True)
