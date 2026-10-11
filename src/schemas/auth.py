from ..utils.validation import FULL_NAME_MAX, LOGIN_NAME_MAX, LOGIN_PASSWORD_MAX
from . import BodySchema
from .fields import Email, LoginText, Password, String, Text, Username


class Register(BodySchema):
    """
    Starts a registration: nothing is stored. The password is chosen when the emailed link is used (RegisterConfirm),
    so a `password` sent here is ignored, like any field this endpoint does not know.
    """

    email = Email(required=True)
    username = Username(required=True)
    full_name = Text(FULL_NAME_MAX, non_empty=False, allow_null=True, load_default="")


class Login(BodySchema):
    """
    Strings of a sane size: a password that fails the registration policy is a wrong credential (401), not a
    400. Only a value that no account can have (control characters, beyond the column or a thousand characters)
    is refused outright.
    """

    username = LoginText(LOGIN_NAME_MAX, required=True)
    password = LoginText(LOGIN_PASSWORD_MAX, required=True)


class EmailOnly(BodySchema):
    email = Email(required=True)


class TokenOnly(BodySchema):
    token = String(required=True, message="token must be a string")


class PasswordResetConfirm(BodySchema):
    token = String(required=True, message="token must be a string")
    password = Password(required=True)


class RegisterConfirm(PasswordResetConfirm):
    """The token from the registration email and the password the new account will have."""
