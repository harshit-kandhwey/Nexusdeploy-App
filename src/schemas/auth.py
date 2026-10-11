from ..utils.validation import FULL_NAME_MAX
from . import BodySchema
from .fields import Email, Password, String, Text, Username


class Register(BodySchema):
    """
    Starts a registration: nothing is stored. The password is chosen when the emailed link is used (RegisterConfirm),
    so a `password` sent here is ignored, like any field this endpoint does not know.
    """

    email = Email(required=True)
    username = Username(required=True)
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


class RegisterConfirm(PasswordResetConfirm):
    """The token from the registration email and the password the new account will have."""
