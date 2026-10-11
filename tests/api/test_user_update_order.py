"""An admin's update that names a team that does not exist is refused before any admin row is locked.

The last-admin check locks every active admin row (FOR UPDATE). Doing that for a request that was always going to be
a 400 holds those locks, and blocks other admin updates, for nothing.
"""

from unittest.mock import patch

from src.api.v1 import users as users_module
from src.extensions import db
from src.models.user import User


def _admin_id(app):
    with app.app_context():
        return User.query.filter_by(username="adminuser").one().id


def test_an_unknown_team_is_a_400_before_the_admin_rows_are_locked(app, client, admin_headers):
    admin_id = _admin_id(app)

    with patch.object(users_module, "_active_admin_ids", wraps=users_module._active_admin_ids) as lock:
        r = client.put(
            f"/api/v1/users/{admin_id}", headers=admin_headers, json={"role": "developer", "team_id": 999999}
        )

    assert r.status_code == 400 and "999999" in r.get_json()["error"]
    lock.assert_not_called()
    with app.app_context():
        assert db.session.get(User, admin_id).role == "admin"  # nothing was applied


def test_a_valid_team_still_reaches_the_last_admin_check(app, client, admin_headers):
    admin_id = _admin_id(app)
    with app.app_context():
        team_id = db.session.get(User, admin_id).team_id

    with patch.object(users_module, "_active_admin_ids", wraps=users_module._active_admin_ids) as lock:
        r = client.put(
            f"/api/v1/users/{admin_id}", headers=admin_headers, json={"role": "developer", "team_id": team_id}
        )

    assert r.status_code == 409  # the only admin cannot demote themselves
    lock.assert_called_once()
