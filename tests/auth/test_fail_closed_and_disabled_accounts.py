"""
The security branches that decide "no": a token is refused when its revocation cannot be checked, and a
deactivated account gets nothing through login, refresh or an API key.
"""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src import extensions
from src.extensions import db
from src.models.team import Team
from src.models.user import User
from src.utils.decorators import get_current_user_or_401


def _deactivate_without_ending_sessions(client, username="testuser"):
    """is_active off, token_version untouched: the token is still current, so only the account check can refuse."""
    with client.application.app_context():
        user = User.query.filter_by(username=username).first()
        user.is_active = False
        db.session.commit()


# --- the blocklist check fails closed ---------------------------------------------------------------------------


def test_a_token_is_refused_when_there_is_no_redis_client(client, auth_headers):
    with patch.object(extensions, "redis_client", None):
        response = client.get("/api/v1/auth/me", headers=auth_headers)
    assert response.status_code == 401
    assert response.get_json()["error"] == "Token has been revoked"


def test_a_token_is_refused_when_redis_raises(client, auth_headers):
    broken = MagicMock()
    broken.exists.side_effect = ConnectionError("redis is down")
    with patch.object(extensions, "redis_client", broken):
        response = client.get("/api/v1/auth/me", headers=auth_headers)
    assert response.status_code == 401


def test_the_same_token_works_while_redis_is_there(client, auth_headers):
    assert client.get("/api/v1/auth/me", headers=auth_headers).status_code == 200


# --- a deactivated account -------------------------------------------------------------------------------------


def test_login_with_the_right_password_is_403_for_a_deactivated_account(client, auth_headers):
    _deactivate_without_ending_sessions(client)
    response = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})
    assert response.status_code == 403
    assert "access_token" not in response.get_json()


def test_refresh_is_403_for_a_deactivated_account(client):
    with client.application.app_context():
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        user = User(email="r@example.com", username="refresher", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    tokens = client.post("/api/v1/auth/login", json={"username": "refresher", "password": "password123"}).get_json()
    _deactivate_without_ending_sessions(client, "refresher")
    response = client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {tokens['refresh_token']}"})
    assert response.status_code == 403


# --- API key authentication ------------------------------------------------------------------------------------


@pytest.fixture
def key(client, auth_headers):
    return client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "ci"}).get_json()["key"]


def test_an_api_key_of_the_wrong_scope_is_403(client, key):
    with client.application.test_request_context(headers={"X-Api-Key": key}):
        user, error = get_current_user_or_401(allow_api_key_scope="write")
    assert user is None
    assert error[1] == 403


def test_an_api_key_of_a_deactivated_owner_is_403(client, key):
    _deactivate_without_ending_sessions(client)
    response = client.get("/api/v1/search?q=anything", headers={"X-Api-Key": key})
    assert response.status_code == 403


def test_a_token_for_a_user_that_no_longer_exists_is_401(client, auth_headers):
    with (
        client.application.test_request_context(),
        patch("src.utils.decorators.get_jwt_identity", return_value="99999"),
    ):
        user, error = get_current_user_or_401()
    assert user is None
    assert error[1] == 401


def test_a_failed_last_used_stamp_does_not_fail_the_request(client, key):
    with patch.object(db.session, "commit", side_effect=SQLAlchemyError("stamp failed")) as commit:
        response = client.get("/api/v1/search?q=anything", headers={"X-Api-Key": key})
    assert commit.called
    assert response.status_code == 200
