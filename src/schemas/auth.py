from ..utils.validation import FULL_NAME_MAX
from . import BodySchema
from .fields import Email, Password, String, Text, Username


class Register(BodySchema):
    email = Email(required=True)
    username = Username(required=True)
    password = Password(required=True)
    full_name = Text(FULL_NAME_MAX, non_empty=False, allow_null=True, load_default="")


class Login(BodySchema):
    """Any strings: a password that fails the registration policy is a wrong credential (401), not a 400."""

    username = String(required=True, message="username and password must be strings")
    password = String(required=True, message="username and password must be strings")


class EmailOnly(BodySchema):
    email = Email(required=True)


class TokenOnly(BodySchema):
    token = String(required=True, message="token must be a string")


class PasswordResetConfirm(BodySchema):
    token = String(required=True, message="token must be a string")
    password = Password(required=True)
