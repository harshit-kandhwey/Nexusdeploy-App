"""G6: the idempotency store itself — reservation, replay, conflict, and fail-open on a Redis outage."""

import json
from unittest.mock import patch

import pytest

from src.services.idempotency import IdempotencyConflict, IdempotencyInProgress, begin, finish


def test_no_redis_client_fails_open(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client = None
        status, body = begin(1, "POST /tasks", "k1", {"a": 1})
    assert (status, body) == (None, None)


def test_first_call_reserves_and_returns_unseen(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.return_value = True
        status, body = begin(1, "POST /tasks", "k1", {"a": 1})
    assert (status, body) == (None, None)
    mock_ext.redis_client.set.assert_called_once()
    _, kwargs = mock_ext.redis_client.set.call_args
    assert kwargs["nx"] is True


def test_replay_returns_the_stored_response_for_a_matching_body(app):
    stored = json.dumps({"fingerprint": "irrelevant", "status": 201, "body": {"id": 5}})
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.return_value = False  # already reserved
        mock_ext.redis_client.get.return_value = stored
        with patch("src.services.idempotency._fingerprint", return_value="irrelevant"):
            status, body = begin(1, "POST /tasks", "k1", {"a": 1})
    assert (status, body) == (201, {"id": 5})


def test_a_different_body_with_the_same_key_raises_conflict(app):
    stored = json.dumps({"fingerprint": "fp-of-first-body", "status": 201, "body": {"id": 5}})
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.return_value = False
        mock_ext.redis_client.get.return_value = stored
        with pytest.raises(IdempotencyConflict):
            begin(1, "POST /tasks", "k1", {"a": "a different body"})


def test_reservation_with_no_finished_response_yet_is_in_progress(app):
    """Used to be treated as unseen (the request ran twice); now it is refused (see test_idempotency_in_progress.py)."""
    stored = json.dumps({"fingerprint": "irrelevant"})  # begin() reserved it, finish() has not run
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.return_value = False
        mock_ext.redis_client.get.return_value = stored
        with patch("src.services.idempotency._fingerprint", return_value="irrelevant"):
            with pytest.raises(IdempotencyInProgress):
                begin(1, "POST /tasks", "k1", {"a": 1})


def test_expired_reservation_between_the_failed_set_and_the_read_is_treated_as_unseen(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.return_value = False
        mock_ext.redis_client.get.return_value = None
        status, body = begin(1, "POST /tasks", "k1", {"a": 1})
    assert (status, body) == (None, None)


def test_begin_swallows_a_redis_exception_and_fails_open(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.side_effect = Exception("boom")
        status, body = begin(1, "POST /tasks", "k1", {"a": 1})
    assert (status, body) == (None, None)


def test_finish_stores_status_and_body(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        finish(1, "POST /tasks", "k1", {"a": 1}, 201, {"id": 5})
    mock_ext.redis_client.set.assert_called_once()
    args, kwargs = mock_ext.redis_client.set.call_args
    record = json.loads(args[1])
    assert record["status"] == 201 and record["body"] == {"id": 5}
    assert kwargs["ex"] > 0


def test_finish_swallows_a_redis_exception_but_logs_it(app, caplog):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.set.side_effect = Exception("boom")
        finish(1, "POST /tasks", "secret-key-1", {"a": 1}, 201, {"id": 5})  # must not raise

    assert "could not store the finished response for POST /tasks" in caplog.text
    assert "secret-key-1" not in caplog.text


def test_finish_with_no_redis_client_is_a_no_op(app):
    with app.app_context(), patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client = None
        finish(1, "POST /tasks", "k1", {"a": 1}, 201, {"id": 5})  # must not raise
