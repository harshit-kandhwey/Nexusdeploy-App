"""
Signed, expiring tokens for password reset and email verification.

Stateless: nothing is stored, so there is no table to clean up and a token cannot outlive a
secret rotation. Each token is bound to the state it is meant to change, which is what makes
it single-use without a database row:

    password reset      bound to a fingerprint of the current password hash, so it stops
                        working the moment the password changes (by this token or any other way)
    email verification  bound to the address it was sent to, and spent once that address is verified
    registration        carries the address, user name and display name of an account that does not exist yet;
                        spent once that account exists (the address is then taken). No password: it is chosen
                        when the link is used, so no credential travels in the email

Each purpose has its own salt, so a token for one cannot be replayed as the other.
"""

import hashlib

from flask import current_app
from itsdangerous import BadData, URLSafeTimedSerializer

_RESET_SALT = "account-token:password-reset"
_VERIFY_SALT = "account-token:email-verification"
_REGISTER_SALT = "account-token:registration"


def _serializer(salt):
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=salt)


def _password_fingerprint(user):
    return hashlib.sha256(user.password_hash.encode("utf-8")).hexdigest()[:32]


def make_password_reset_token(user):
    return _serializer(_RESET_SALT).dumps({"uid": user.id, "pw": _password_fingerprint(user)})


def make_email_verification_token(user):
    return _serializer(_VERIFY_SALT).dumps({"uid": user.id, "email": user.email})


def make_registration_token(email, username, full_name):
    return _serializer(_REGISTER_SALT).dumps({"email": email, "username": username, "full_name": full_name})


def registration_from_token(token):
    """(email, username, full_name) the token was issued for (full_name may be None), or None if invalid or expired."""
    payload = _load(_REGISTER_SALT, token, current_app.config["EMAIL_VERIFICATION_TTL_SECONDS"])
    if not payload or not isinstance(payload.get("email"), str) or not isinstance(payload.get("username"), str):
        return None
    return payload["email"], payload["username"], payload.get("full_name")


def _load(salt, token, max_age):
    """The payload, or None for a token that is forged, expired or malformed."""
    try:
        payload = _serializer(salt).loads(token, max_age=max_age)
    except BadData:
        return None
    return payload if isinstance(payload, dict) else None


def user_for_password_reset_token(token, session):
    """The user a reset token was issued for, or None if it is invalid, expired or already used."""
    from ..models.user import User

    payload = _load(_RESET_SALT, token, current_app.config["PASSWORD_RESET_TTL_SECONDS"])
    if not payload:
        return None
    user = session.get(User, payload.get("uid"))
    if user is None or payload.get("pw") != _password_fingerprint(user):
        return None
    return user


def user_for_email_verification_token(token, session):
    """The user a verification token was issued for, or None if it is invalid, expired or already used."""
    from ..models.user import User

    payload = _load(_VERIFY_SALT, token, current_app.config["EMAIL_VERIFICATION_TTL_SECONDS"])
    if not payload:
        return None
    user = session.get(User, payload.get("uid"))
    if user is None or payload.get("email") != user.email:
        return None
    if user.email_verified_at is not None:
        return None  # single use: a leaked link stops working once the address is verified
    return user


def link_for(path_setting, token):
    """
    The URL to put in an email. ``path_setting`` names a config value holding a URL template
    with a ``{token}`` placeholder (the front end's page); unset, the email carries the token
    alone and says so.
    """
    template = current_app.config.get(path_setting)
    if not template:
        return None
    return template.replace("{token}", token)
