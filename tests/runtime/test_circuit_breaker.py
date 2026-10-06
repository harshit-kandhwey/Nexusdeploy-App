from unittest.mock import patch

import pytest

from src.services import circuit_breaker

# The client is looked up on src.extensions at call time (it is created when the app is built), so that is
# what these tests patch. No Flask app context is needed: the module never touches current_app.


class Boom(Exception):
    """A stand-in for an adapter's own error type (EmailError, StorageError, ...)."""


def test_is_open_false_when_no_open_key():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 0
        assert circuit_breaker.is_open("email") is False


def test_is_open_true_when_open_key_present():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 1
        assert circuit_breaker.is_open("email") is True


def test_is_open_fails_open_on_redis_exception():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.side_effect = Exception("boom")
        assert circuit_breaker.is_open("email") is False


def _pipeline_returning(mock_redis, failures):
    """The breaker counts through one transactional pipeline; this makes its execute() report `failures`."""
    pipe = mock_redis.pipeline.return_value
    pipe.execute.return_value = [failures, True]
    return pipe


def test_record_failure_increments_and_sets_expiry_below_threshold():
    with patch("src.extensions.redis_client") as mock_redis:
        pipe = _pipeline_returning(mock_redis, 2)
        circuit_breaker.record_failure("email", threshold=5, open_seconds=60)
    mock_redis.pipeline.assert_called_once_with(transaction=True)
    pipe.incr.assert_called_once_with("cb_fail:email")
    pipe.expire.assert_called_once_with("cb_fail:email", 60)
    pipe.execute.assert_called_once_with()
    mock_redis.set.assert_not_called()


def test_the_counter_and_its_expiry_are_never_sent_as_separate_commands():
    """If expire failed after a bare incr the counter would have no TTL and failures would add up for weeks."""
    with patch("src.extensions.redis_client") as mock_redis:
        _pipeline_returning(mock_redis, 1)
        circuit_breaker.record_failure("email", threshold=5, open_seconds=60)
    mock_redis.incr.assert_not_called()
    mock_redis.expire.assert_not_called()


def test_record_failure_opens_the_breaker_at_threshold():
    """Guards the >= comparison specifically: a plant using > would miss the
    failure that exactly reaches the threshold."""
    with patch("src.extensions.redis_client") as mock_redis:
        _pipeline_returning(mock_redis, 5)
        circuit_breaker.record_failure("email", threshold=5, open_seconds=60)
    mock_redis.set.assert_called_once_with("cb_open:email", "1", ex=60)


def test_record_failure_threshold_zero_or_less_does_nothing():
    with patch("src.extensions.redis_client") as mock_redis:
        circuit_breaker.record_failure("email", threshold=0, open_seconds=60)
    mock_redis.pipeline.assert_not_called()


def test_record_failure_swallows_redis_exception():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.pipeline.return_value.execute.side_effect = Exception("boom")
        circuit_breaker.record_failure("email", threshold=5, open_seconds=60)  # must not raise


def test_record_success_deletes_both_keys():
    with patch("src.extensions.redis_client") as mock_redis:
        circuit_breaker.record_success("email")
    mock_redis.delete.assert_called_once_with("cb_fail:email", "cb_open:email")


def test_record_success_swallows_redis_exception():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.delete.side_effect = Exception("boom")
        circuit_breaker.record_success("email")  # must not raise


def test_guard_raises_without_running_the_call_when_open():
    """The body inside `with guard(...)` must never execute while the breaker is open —
    a weaker plant that only checked the raised type would miss a guard that opened
    late (after the call already ran)."""
    ran = False
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 1
        with pytest.raises(Boom):
            with circuit_breaker.guard("email", Boom, threshold=5, open_seconds=60):
                ran = True
    assert ran is False


def test_guard_records_success_when_the_call_succeeds():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 0
        with circuit_breaker.guard("email", Boom, threshold=5, open_seconds=60):
            pass
    mock_redis.delete.assert_called_once_with("cb_fail:email", "cb_open:email")
    mock_redis.incr.assert_not_called()


def test_guard_records_failure_when_error_cls_is_raised():
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 0
        pipe = _pipeline_returning(mock_redis, 1)
        with pytest.raises(Boom):
            with circuit_breaker.guard("email", Boom, threshold=5, open_seconds=60):
                raise Boom("smtp down")
    pipe.incr.assert_called_once_with("cb_fail:email")


def test_guard_leaves_state_untouched_for_an_unrelated_exception():
    """A 4xx-style rejection (wrong error type) means the connection worked — it must
    neither open the breaker nor be swallowed."""
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.exists.return_value = 0
        with pytest.raises(ValueError):
            with circuit_breaker.guard("email", Boom, threshold=5, open_seconds=60):
                raise ValueError("rejected, not a connection fault")
    mock_redis.incr.assert_not_called()
    mock_redis.delete.assert_not_called()


def test_against_a_real_redis_the_counter_counts_expires_and_opens(app):
    """The pipeline form, run for real: the counter has a TTL, and the threshold opens the breaker."""
    from src import extensions

    name = "test-real-pipeline"
    keys = (f"cb_fail:{name}", f"cb_open:{name}")
    with app.app_context():
        try:
            extensions.redis_client.delete(*keys)
            circuit_breaker.record_failure(name, threshold=3, open_seconds=30)
            circuit_breaker.record_failure(name, threshold=3, open_seconds=30)
            assert int(extensions.redis_client.get(keys[0])) == 2
            assert 0 < extensions.redis_client.ttl(keys[0]) <= 30
            assert circuit_breaker.is_open(name) is False

            circuit_breaker.record_failure(name, threshold=3, open_seconds=30)
            assert circuit_breaker.is_open(name) is True
        finally:
            extensions.redis_client.delete(*keys)
