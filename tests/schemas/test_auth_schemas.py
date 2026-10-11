"""
D17: registration and login bodies are validated by schemas. Same statuses and messages as the
hand-written checks, plus a per-field `errors` map on a 400.
"""

import pytest
from conftest import complete_registration

from src.models.user import User
from src.services import account_tokens
from src.utils.validation import FULL_NAME_MAX

GOOD = {"email": "new@x.com", "username": "newuser"}
NOT_OBJECT = [[], "text", 5]


def _register(client, **body):
    """Step one: ask for the emailed link."""
    return client.post("/api/v1/auth/register", json={**GOOD, **body})


def _complete(client, **fields):
    """Both steps; the response is that of the confirmation."""
    return complete_registration(
        client, **{"email": "new@x.com", "username": "newuser", "password": "password123", **fields}
    )


def _confirm(client, token=None, **body):
    with client.application.app_context():
        token = token or account_tokens.make_registration_token("new@x.com", "newuser", "")
    return client.post("/api/v1/auth/register/confirm", json={"token": token, "password": "password123", **body})


def _user(app, username):
    with app.app_context():
        return User.query.filter_by(username=username).first()


# ── register ─────────────────────────────────────────────────────────────────


def test_register_reports_every_missing_field(client):
    r = client.post("/api/v1/auth/register", json={})

    assert r.status_code == 400 and r.json["error"] == "Missing required fields: email, username"
    assert set(r.json["errors"]) == {"email", "username"}


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("email", 5, "email must be a string"),
        ("email", "nope", "email must be a valid address such as name@example.com"),
        ("username", "ab", "username must be at least 3 characters"),
        (
            "username",
            "bad name",
            "username may only contain letters, digits, '.', '_' and '-', and must start with a letter or digit",
        ),
        ("username", None, "username must be a string"),
        ("full_name", 7, "full_name must be a string"),
        ("full_name", "x" * (FULL_NAME_MAX + 1), f"full_name must be at most {FULL_NAME_MAX} characters"),
    ],
)
def test_register_refuses_a_bad_value_and_creates_nobody(app, client, field, value, message):
    r = _register(client, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}
    with app.app_context():
        assert User.query.count() == 0


@pytest.mark.parametrize(
    "password, message",
    [
        ("short", "Password must be at least 8 characters"),
        ("x" * 73, "Password must be at most 72 bytes (bcrypt truncates beyond this)"),
        (12345678, "Password must be a string"),
    ],
)
def test_the_confirmation_refuses_a_bad_password_and_creates_nobody(app, client, password, message):
    r = _confirm(client, password=password)

    assert r.status_code == 400 and r.json == {"error": message, "errors": {"password": message}}
    with app.app_context():
        assert User.query.count() == 0


def test_the_confirmation_reports_a_missing_token_and_password(client):
    r = client.post("/api/v1/auth/register/confirm", json={})

    assert r.status_code == 400 and set(r.json["errors"]) == {"token", "password"}


def test_register_lowercases_identifiers_and_defaults_the_name(client):
    r = _complete(client, email="Mixed@X.com", username="MixedCase")

    assert r.status_code == 201
    assert r.json["user"]["username"] == "mixedcase" and r.json["user"]["email"] == "mixed@x.com"
    assert r.json["user"]["full_name"] == ""


def test_register_accepts_a_null_name_and_trims_it(client):
    assert _complete(client, full_name=None).json["user"]["full_name"] is None
    assert (
        _complete(client, email="b@x.com", username="second", full_name="  Padded  ").json["user"]["full_name"]
        == "Padded"
    )


@pytest.mark.parametrize("extra", [{"role": "admin"}, {"is_active": False}, {"team_id": 1}, {"id": 999}])
def test_register_ignores_fields_that_would_escalate(app, client, extra):
    r = _confirm(client, **extra)

    assert r.status_code == 201
    user = _user(app, "newuser")
    assert user.role == "developer" and user.is_active and user.team_id is None and user.id != 999


def test_confirming_twice_answers_a_duplicate_with_409(client):
    _complete(client)

    assert _complete(client).status_code == 409


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_register_refuses_a_body_that_is_not_an_object(client, body):
    r = client.post("/api/v1/auth/register", json=body)

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


# ── login ────────────────────────────────────────────────────────────────────


def test_login_requires_both_fields(client):
    r = client.post("/api/v1/auth/login", json={})

    assert r.status_code == 400 and r.json["error"] == "Missing required fields: username, password"


@pytest.mark.parametrize(
    "body", [{"username": 5, "password": "x"}, {"username": "u", "password": None}, {"username": ["u"], "password": {}}]
)
def test_login_refuses_non_strings(client, body):
    r = client.post("/api/v1/auth/login", json=body)

    assert r.status_code == 400 and r.json["error"] == "username and password must be strings"


def test_login_does_not_apply_the_password_policy(client, auth_headers):
    """A password that would fail registration is a wrong credential (401), not a 400."""
    for password in ("x", "y" * 200):
        r = client.post("/api/v1/auth/login", json={"username": "testuser", "password": password})
        assert r.status_code == 401


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_login_refuses_a_body_that_is_not_an_object(client, body):
    assert client.post("/api/v1/auth/login", json=body).status_code == 400
