"""G7 (first slice): every error response carries an "error" string key, uniformly, whether it
comes from this app's own error handlers or from flask-jwt-extended's own JWT checks. The
JWT-specific responses also keep their original "msg" key so an existing client reading it sees
no difference — this is additive, not a breaking rename."""

from datetime import timedelta

from flask_jwt_extended import create_access_token

from src.extensions import db
from src.models.team import Team
from src.models.user import User


def _make_user(app):
    with app.app_context():
        team = Team(name="Envelope Team")
        db.session.add(team)
        db.session.commit()
        user = User(email="env@x.com", username="envuser", full_name="Env", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        return user.id


def test_a_missing_token_is_401_with_an_error_key(client):
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 401
    assert "error" in r.json and r.json["error"] == r.json["msg"]


def test_a_malformed_token_is_422_with_an_error_key(client):
    r = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not-a-real-token"})
    assert r.status_code == 422
    assert "error" in r.json and r.json["error"] == r.json["msg"]


def test_an_expired_token_is_401_with_an_error_key(app, client):
    user_id = _make_user(app)
    with app.app_context():
        token = create_access_token(identity=str(user_id), expires_delta=timedelta(seconds=-1))

    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert r.json == {"msg": "Token has expired", "error": "Token has expired"}


def test_a_validation_error_already_has_an_error_key(client, auth_headers):
    r = client.post("/api/v1/tasks", headers=auth_headers, json={})
    assert r.status_code == 400
    assert "error" in r.json


def test_a_404_already_has_an_error_key(client, auth_headers):
    r = client.get("/api/v1/tasks/999999", headers=auth_headers)
    assert r.status_code == 404
    assert "error" in r.json
