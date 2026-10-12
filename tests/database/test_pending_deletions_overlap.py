"""Two overlapping runs of the pending-deletion retry split the rows between them (PostgreSQL)."""

import os
import threading
import time
from datetime import timedelta
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.pending_deletion import PendingDeletion
from src.models.types import utcnow
from src.services import storage_cleanup

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="row locks need PostgreSQL"
)


class SlowBackend:
    def __init__(self):
        self.deleted = []
        self.lock = threading.Lock()

    def delete(self, key):
        time.sleep(0.5)
        with self.lock:
            self.deleted.append(key)


def test_two_overlapping_runs_delete_each_object_once(app):
    keys = [f"k/{i}" for i in range(4)]
    with app.app_context():
        for key in keys:
            db.session.add(
                PendingDeletion(storage_key=key, reason="test", next_attempt_at=utcnow() - timedelta(minutes=1))
            )
        db.session.commit()

    backend = SlowBackend()
    results = []

    def run():
        with app.app_context():
            results.append(storage_cleanup.retry_pending())

    with patch("src.services.storage_cleanup.get_storage_backend", return_value=backend):
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

    assert len(results) == 2, "a run did not finish (or raised)"
    assert sorted(backend.deleted) == keys  # every object exactly once, not twice
    assert sum(removed for removed, _failing, _gave_up in results) == len(keys)
    with app.app_context():
        assert PendingDeletion.query.count() == 0


def test_no_row_of_the_claimed_batch_is_locked_while_storage_is_called(app):
    """A second session can take the lock of a claimed row during the delete: the run holds no row lock."""
    from sqlalchemy import text

    with app.app_context():
        for i in range(2):
            db.session.add(
                PendingDeletion(storage_key=f"k/{i}", reason="test", next_attempt_at=utcnow() - timedelta(minutes=1))
            )
        db.session.commit()

    outcome = []

    class ProbingBackend:
        def delete(self, key):
            with db.engine.connect() as other:
                try:
                    other.execute(text("SET lock_timeout = '2s'"))
                    rows = other.execute(
                        text("SELECT id FROM pending_deletions WHERE storage_key = :k FOR UPDATE NOWAIT"), {"k": key}
                    ).all()
                    outcome.append(len(rows))
                except Exception as e:  # a lock held by the run
                    outcome.append(type(e).__name__)
                finally:
                    other.rollback()

    with app.app_context(), patch("src.services.storage_cleanup.get_storage_backend", return_value=ProbingBackend()):
        storage_cleanup.retry_pending()

    assert outcome == [1, 1]
