"""SA-29: the deployed minimum password length is 12. Existing passwords keep working: only a password being set
(registration confirm, reset confirm, change) is held to it. The suite's own config keeps a lower minimum so its
many short fixture passwords stay valid; these tests put the shipped default back."""

import pytest

from src.config import Config, DevelopmentConfig, ProductionConfig
from src.config import config as configs
from src.utils.validation import ValidationError, validate_password

ELEVEN = "elevenchars"
TWELVE = "twelve chars"


def test_the_default_minimum_is_twelve():
    assert Config.MIN_PASSWORD_LENGTH == 12
    assert DevelopmentConfig.MIN_PASSWORD_LENGTH == 12
    assert ProductionConfig.MIN_PASSWORD_LENGTH == 12


def test_the_shipped_configs_other_than_testing_use_the_default():
    for name, cls in configs.items():
        if name != "testing":
            assert cls.MIN_PASSWORD_LENGTH == Config.MIN_PASSWORD_LENGTH, name


def test_the_validator_default_is_the_configured_default():
    with pytest.raises(ValidationError, match="at least 12 characters"):
        validate_password(ELEVEN)
    assert validate_password(TWELVE) == TWELVE


def test_the_72_byte_ceiling_is_unchanged():
    assert validate_password("a" * 72) == "a" * 72
    with pytest.raises(ValidationError, match="at most 72 bytes"):
        validate_password("a" * 73)


@pytest.fixture
def default_minimum(app):
    app.config["MIN_PASSWORD_LENGTH"] = Config.MIN_PASSWORD_LENGTH


@pytest.fixture
def me_id(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json["id"]


def test_an_eleven_character_password_is_refused_on_change(client, auth_headers, me_id, default_minimum):
    body = {"current_password": "password123", "password": ELEVEN}
    r = client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json=body)

    assert r.status_code == 400
    assert "Password must be at least 12 characters" in str(r.get_json())


def test_a_twelve_character_password_is_accepted_on_change(client, auth_headers, me_id, default_minimum):
    body = {"current_password": "password123", "password": TWELVE}

    assert client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json=body).status_code == 200
    assert client.post("/api/v1/auth/login", json={"username": "testuser", "password": TWELVE}).status_code == 200


def test_an_existing_short_password_still_logs_in(client, auth_headers, default_minimum):
    """The fixture account has "password123" (11 characters): the minimum is not applied to a login."""
    r = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})

    assert r.status_code == 200


@pytest.mark.parametrize("path", ["/api/v1/auth/register/confirm", "/api/v1/auth/password-reset/confirm"])
def test_the_confirm_routes_hold_a_new_password_to_the_minimum(client, default_minimum, path):
    r = client.post(path, json={"token": "not-a-real-token", "password": ELEVEN})

    assert r.status_code == 400
    assert "Password must be at least 12 characters" in str(r.get_json())
