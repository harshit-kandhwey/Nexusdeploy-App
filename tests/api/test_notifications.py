"""
F2: the notifications list/mark-read endpoints, own-notifications-only scoping, and the
notify() service that writes an in-app row and emails unless the user opted out.
"""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.notification import Notification
from src.models.user import User
from src.services.notifications import notify

GET_EMAIL_BACKEND = "src.services.notifications.get_email_backend"


@pytest.fixture
def me(app, client, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        return {"id": user.id, "h": auth_headers}


def _notify(app, user_id, **overrides):
    with app.app_context():
        user = db.session.get(User, user_id)
        kwargs = {"title": "Hi", "body": "body text", "entity_type": "task", "entity_id": 1}
        kwargs.update(overrides)
        with patch(GET_EMAIL_BACKEND):
            notify(user, "task_assigned", **kwargs)


# ── notify() service ─────────────────────────────────────────────────────────


def test_notify_writes_an_in_app_row(app, me):
    _notify(app, me["id"])

    with app.app_context():
        row = Notification.query.filter_by(user_id=me["id"]).first()
        assert row is not None
        assert row.title == "Hi" and row.read_at is None


def test_notify_sends_email_by_default(app, me):
    with app.app_context():
        user = db.session.get(User, me["id"])
        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            notify(user, "task_assigned", title="Hi", body="body")

    mock_get_backend.return_value.send.assert_called_once_with(user.email, "Hi", "body")


def test_notify_skips_email_when_the_user_opted_out(app, me):
    with app.app_context():
        user = db.session.get(User, me["id"])
        user.notify_email_on_assignment = False
        db.session.commit()

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            notify(user, "task_assigned", title="Hi", body="body")

    mock_get_backend.return_value.send.assert_not_called()


def test_notify_still_writes_the_in_app_row_when_email_is_opted_out(app, me):
    with app.app_context():
        user = db.session.get(User, me["id"])
        user.notify_email_on_assignment = False
        db.session.commit()

        with patch(GET_EMAIL_BACKEND):
            notify(user, "task_assigned", title="Hi", body="body")

        assert Notification.query.filter_by(user_id=me["id"]).count() == 1


def test_notify_does_not_raise_when_email_sending_fails(app, me):
    from src.adapters.email import EmailError

    with app.app_context():
        user = db.session.get(User, me["id"])
        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            mock_get_backend.return_value.send.side_effect = EmailError("smtp down")
            notify(user, "task_assigned", title="Hi", body="body")  # must not raise

        assert Notification.query.filter_by(user_id=me["id"]).count() == 1


# ── GET /notifications ───────────────────────────────────────────────────────


def test_get_notifications_lists_only_the_callers_own(app, client, me, admin_headers):
    _notify(app, me["id"])
    with app.app_context():
        admin = User.query.filter_by(username="adminuser").first()
        admin_id = admin.id
    _notify(app, admin_id)

    r = client.get("/api/v1/notifications", headers=me["h"])

    assert r.status_code == 200
    assert r.json["total"] == 1
    assert r.json["notifications"][0]["title"] == "Hi"


def test_get_notifications_unread_filter(app, client, me):
    _notify(app, me["id"])
    with app.app_context():
        n = Notification.query.filter_by(user_id=me["id"]).first()
        client.put(f"/api/v1/notifications/{n.id}/read", headers=me["h"])
    _notify(app, me["id"])

    r = client.get("/api/v1/notifications?unread=true", headers=me["h"])

    assert r.status_code == 200
    assert r.json["total"] == 1


# ── PUT /notifications/{id}/read ─────────────────────────────────────────────


def test_mark_read_sets_read_at(app, client, me):
    _notify(app, me["id"])
    with app.app_context():
        n_id = Notification.query.filter_by(user_id=me["id"]).first().id

    r = client.put(f"/api/v1/notifications/{n_id}/read", headers=me["h"])

    assert r.status_code == 200
    assert r.json["read"] is True


def test_mark_read_is_idempotent(app, client, me):
    _notify(app, me["id"])
    with app.app_context():
        n_id = Notification.query.filter_by(user_id=me["id"]).first().id

    client.put(f"/api/v1/notifications/{n_id}/read", headers=me["h"])
    r = client.put(f"/api/v1/notifications/{n_id}/read", headers=me["h"])

    assert r.status_code == 200 and r.json["read"] is True


def test_mark_read_is_denied_for_someone_elses_notification(app, client, me, admin_headers):
    with app.app_context():
        admin = User.query.filter_by(username="adminuser").first()
        admin_id = admin.id
    _notify(app, admin_id)
    with app.app_context():
        n_id = Notification.query.filter_by(user_id=admin_id).first().id

    r = client.put(f"/api/v1/notifications/{n_id}/read", headers=me["h"])

    assert r.status_code == 404


# ── cursor pagination (G7) ────────────────────────────────────────────────────


def test_cursor_walk_visits_every_notification_exactly_once(app, client, me):
    for _ in range(6):
        _notify(app, me["id"])

    seen_ids = []
    cursor = None
    for _ in range(10):
        query = f"?per_page=2&cursor={cursor}" if cursor else "?per_page=2"
        body = client.get(f"/api/v1/notifications{query}", headers=me["h"]).json
        seen_ids.extend(n["id"] for n in body["notifications"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert cursor is None
    assert len(seen_ids) == len(set(seen_ids)) == 6


def test_notifications_invalid_cursor_is_400(client, me):
    r = client.get("/api/v1/notifications?cursor=not-valid", headers=me["h"])
    assert r.status_code == 400


def test_notifications_offset_mode_carries_a_next_cursor(app, client, me):
    for _ in range(3):
        _notify(app, me["id"])

    r = client.get("/api/v1/notifications?per_page=2", headers=me["h"])
    assert r.status_code == 200
    assert r.json["next_cursor"] is not None
