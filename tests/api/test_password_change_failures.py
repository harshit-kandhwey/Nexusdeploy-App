"""A wrong current_password on a password change is audited and rate limited.

Someone holding only a stolen access token can try to guess the password through PUT /users/{id}. Each wrong guess
writes an audit row, and the tenth wrong guess in an hour locks further password changes for that user until the
hour is over (a correct password is not counted, and other profile edits are not affected).
"""

import random

import pytest

from src import create_app
from src.config import TestingConfig
from src.extensions import db, limiter
from src.models.audit_log import AuditLog
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def limited_client(monkeypatch):
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    app = create_app("testing")
    limiter.reset()
    with app.app_context():
        db.create_all()
        team = Team(name="T")
        db.session.add(team)
        db.session.flush()
        user = User(email="u@x.com", username="victim", full_name="V", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        user_id = user.id
        client = app.test_client()
        # a client address of its own, so the limiter's storage cannot carry counts over from another test
        address = f"10.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"
        token = client.post(
            "/api/v1/auth/login",
            json={"username": "victim", "password": "password123"},
            environ_base={"REMOTE_ADDR": address},
        ).get_json()["access_token"]
        yield client, {"Authorization": f"Bearer {token}"}, user_id, address
        db.session.remove()
        db.drop_all()


def _change(client, headers, user_id, address, current):
    return client.put(
        f"/api/v1/users/{user_id}",
        headers=headers,
        json={"current_password": current, "password": "a-brand-new-pass-1"},
        environ_base={"REMOTE_ADDR": address},
    )


def test_a_wrong_current_password_writes_an_audit_row(limited_client):
    client, headers, user_id, address = limited_client

    assert _change(client, headers, user_id, address, "wrong").status_code == 400

    rows = AuditLog.query.filter_by(action="password_change_failed").all()
    assert len(rows) == 1
    assert (rows[0].entity_type, rows[0].entity_id, rows[0].user_id) == ("user", user_id, user_id)
    assert rows[0].changes == {} and "wrong" not in str(rows[0].changes)


def test_a_correct_password_writes_no_failure_row(limited_client):
    client, headers, user_id, address = limited_client

    assert _change(client, headers, user_id, address, "password123").status_code == 200
    assert AuditLog.query.filter_by(action="password_change_failed").count() == 0


def test_the_eleventh_attempt_after_ten_wrong_ones_is_429(limited_client):
    client, headers, user_id, address = limited_client

    codes = [_change(client, headers, user_id, address, "wrong").status_code for _ in range(10)]
    assert codes == [400] * 10

    locked = _change(client, headers, user_id, address, "password123")  # even the right password waits
    assert locked.status_code == 429


def test_other_profile_edits_are_not_limited_by_password_failures(limited_client):
    client, headers, user_id, address = limited_client
    for _ in range(10):
        _change(client, headers, user_id, address, "wrong")

    r = client.put(
        f"/api/v1/users/{user_id}",
        headers=headers,
        json={"full_name": "Renamed"},
        environ_base={"REMOTE_ADDR": address},
    )
    assert r.status_code == 200


def test_the_budget_is_ten_failures_not_nine(limited_client):
    client, headers, user_id, address = limited_client
    assert [_change(client, headers, user_id, address, "wrong").status_code for _ in range(10)] == [400] * 10
