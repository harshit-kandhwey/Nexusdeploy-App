"""
D8: the last active admin cannot be deactivated or demoted, by themselves or by anyone else.
"""

import os
import threading
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.team import Team
from src.models.user import User

ON_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")
MESSAGE = "Cannot remove the last active admin"


def _make_user(username, role="developer", active=True):
    team = Team.query.first() or Team(name="T")
    if team.id is None:
        db.session.add(team)
        db.session.commit()
    user = User(
        email=f"{username}@x.com", username=username, full_name=username, role=role, is_active=active, team_id=team.id
    )
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    return user.id


def _login(client, username):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
    assert r.status_code == 200, r.json
    return {"Authorization": f"Bearer {r.json['access_token']}"}


@pytest.fixture
def sole_admin(app, client):
    with app.app_context():
        admin_id = _make_user("alice", "admin")
    return admin_id, _login(client, "alice")


@pytest.fixture
def two_admins(app, client):
    with app.app_context():
        a, b = _make_user("alice", "admin"), _make_user("bob", "admin")
    return (a, _login(client, "alice")), (b, _login(client, "bob"))


def _state(app, user_id):
    with app.app_context():
        user = db.session.get(User, user_id)
        return user.role, user.is_active


# ── the sole admin ───────────────────────────────────────────────────────────


def test_sole_admin_cannot_deactivate_themselves_via_put(app, client, sole_admin):
    admin_id, headers = sole_admin

    r = client.put(f"/api/v1/users/{admin_id}", headers=headers, json={"is_active": False})

    assert r.status_code == 409 and r.json["error"] == MESSAGE
    assert _state(app, admin_id) == ("admin", True)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200  # tokens were not revoked


def test_sole_admin_cannot_demote_themselves(app, client, sole_admin):
    admin_id, headers = sole_admin

    r = client.put(f"/api/v1/users/{admin_id}", headers=headers, json={"role": "developer"})

    assert r.status_code == 409
    assert _state(app, admin_id) == ("admin", True)


def test_sole_admin_cannot_delete_themselves(app, client, sole_admin):
    admin_id, headers = sole_admin

    r = client.delete(f"/api/v1/users/{admin_id}", headers=headers)

    assert r.status_code == 409 and r.json["error"] == MESSAGE
    assert _state(app, admin_id) == ("admin", True)


def test_a_refused_change_does_not_save_the_other_edits_in_the_same_request(app, client, sole_admin):
    admin_id, headers = sole_admin

    r = client.put(f"/api/v1/users/{admin_id}", headers=headers, json={"full_name": "Renamed", "role": "developer"})

    assert r.status_code == 409
    with app.app_context():
        assert db.session.get(User, admin_id).full_name == "alice"


def test_sole_admin_can_still_edit_themselves_and_keep_the_role(app, client, sole_admin):
    admin_id, headers = sole_admin

    r = client.put(
        f"/api/v1/users/{admin_id}", headers=headers, json={"full_name": "Alice A", "role": "admin", "is_active": True}
    )

    assert r.status_code == 200 and r.json["full_name"] == "Alice A"


# ── more than one admin ──────────────────────────────────────────────────────


def test_an_admin_can_deactivate_another_admin_but_not_then_themselves(app, client, two_admins):
    (a_id, a_headers), (b_id, _) = two_admins

    assert client.put(f"/api/v1/users/{b_id}", headers=a_headers, json={"is_active": False}).status_code == 200
    assert _state(app, b_id) == ("admin", False)

    r = client.put(f"/api/v1/users/{a_id}", headers=a_headers, json={"is_active": False})
    assert r.status_code == 409


def test_an_admin_can_demote_another_admin(app, client, two_admins):
    (_, a_headers), (b_id, _) = two_admins

    assert client.put(f"/api/v1/users/{b_id}", headers=a_headers, json={"role": "manager"}).status_code == 200
    assert _state(app, b_id) == ("manager", True)


def test_an_admin_can_step_down_when_another_admin_remains(app, client, two_admins):
    (a_id, a_headers), _ = two_admins

    r = client.put(f"/api/v1/users/{a_id}", headers=a_headers, json={"role": "developer"})

    assert r.status_code == 200


def test_delete_is_allowed_while_another_admin_remains(app, client, two_admins):
    (_, a_headers), (b_id, _) = two_admins

    assert client.delete(f"/api/v1/users/{b_id}", headers=a_headers).status_code == 200


def test_an_inactive_admin_does_not_count(app, client, sole_admin):
    admin_id, headers = sole_admin
    with app.app_context():
        _make_user("ghost", "admin", active=False)

    r = client.put(f"/api/v1/users/{admin_id}", headers=headers, json={"role": "developer"})

    assert r.status_code == 409


def test_non_admins_can_be_deactivated_freely(app, client, sole_admin):
    admin_id, headers = sole_admin
    with app.app_context():
        dev_id = _make_user("dev1", "developer")

    assert client.put(f"/api/v1/users/{dev_id}", headers=headers, json={"is_active": False}).status_code == 200
    assert client.delete(f"/api/v1/users/{dev_id}", headers=headers).status_code == 200


def test_promoting_a_user_is_never_blocked(app, client, sole_admin):
    _, headers = sole_admin
    with app.app_context():
        dev_id = _make_user("dev1", "developer")

    assert client.put(f"/api/v1/users/{dev_id}", headers=headers, json={"role": "admin"}).status_code == 200


# ── two admins acting at once (needs row locks: PostgreSQL) ──────────────────


@pytest.mark.skipif(not ON_POSTGRES, reason="row locks need PostgreSQL")
def test_two_admins_demoting_each_other_at_once_leave_one(app, two_admins):
    """Without the lock both requests see two admins, both pass, and nobody is admin."""
    (a_id, a_headers), (b_id, b_headers) = two_admins
    # Imported here, not at module level: importing src.api.v1 during collection binds
    # auth.py's `redis_client` to None before any app has created it.
    from src.api.v1 import users as users_module

    meet = threading.Barrier(2)
    original = users_module._active_admin_ids

    def meet_after_counting():
        admins = original()
        try:
            meet.wait(timeout=3)  # unlocked: both threads get here together; locked: the second is still blocked
        except threading.BrokenBarrierError:
            pass
        return admins

    results = {}

    def demote(name, actor_headers, target_id):
        client = app.test_client()
        results[name] = client.put(f"/api/v1/users/{target_id}", headers=actor_headers, json={"role": "developer"})

    with patch.object(users_module, "_active_admin_ids", meet_after_counting):
        threads = [
            threading.Thread(target=demote, args=("a_demotes_b", a_headers, b_id)),
            threading.Thread(target=demote, args=("b_demotes_a", b_headers, a_id)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert sorted(r.status_code for r in results.values()) == [200, 409]
    with app.app_context():
        assert User.query.filter_by(role="admin", is_active=True).count() == 1
