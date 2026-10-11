"""notify(): a redelivered Celery task (same dedup key) must not write a second notification."""

from unittest.mock import patch

import pytest

from src import extensions
from src.extensions import db
from src.models.notification import Notification
from src.models.team import Team
from src.models.user import User
from src.services.notifications import dedup_cache_key, notify


@pytest.fixture
def recipient(app):
    with app.app_context():
        team = Team(name="Dedup Team")
        db.session.add(team)
        db.session.commit()
        user = User(email="dedup@x.com", username="dedup", full_name="Dedup", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        user_id = user.id
        try:
            yield user_id
        finally:
            if extensions.redis_client is not None:
                extensions.redis_client.delete(dedup_cache_key("req-1"), dedup_cache_key("req-2"))


def _count(user_id):
    return Notification.query.filter_by(user_id=user_id).count()


def test_a_repeat_with_the_same_key_writes_one_notification(app, recipient):
    with app.app_context(), patch("src.services.notifications.get_email_backend"):
        user = db.session.get(User, recipient)
        notify(user, "mention", "t", "b", dedup_key="req-1")
        notify(user, "mention", "t", "b", dedup_key="req-1")

        assert _count(recipient) == 1


def test_different_keys_each_write_a_notification(app, recipient):
    with app.app_context(), patch("src.services.notifications.get_email_backend"):
        user = db.session.get(User, recipient)
        notify(user, "mention", "t", "b", dedup_key="req-1")
        notify(user, "mention", "t", "b", dedup_key="req-2")

        assert _count(recipient) == 2


def test_a_failed_write_releases_the_key_so_a_retry_delivers(app, recipient):
    from sqlalchemy.exc import OperationalError

    with app.app_context(), patch("src.services.notifications.get_email_backend"):
        user = db.session.get(User, recipient)
        with patch.object(db.session, "commit", side_effect=OperationalError("c", {}, Exception("down"))):
            with pytest.raises(OperationalError):
                notify(user, "mention", "t", "b", dedup_key="req-2")

        notify(user, "mention", "t", "b", dedup_key="req-2")
        assert _count(recipient) == 1
