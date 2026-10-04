"""A Redis or Celery client error can contain the broker URL with its password. The check's output goes to
the task log, so it names the exception class and says what failed, never the exception text."""

from unittest.mock import patch

from src.cli import queue_depth_check

URL = "redis://:broker-secret-pw@redis.internal:6379/0"


def _env(monkeypatch):
    monkeypatch.setenv("CELERY_BROKER_URL", URL)
    monkeypatch.setenv("CELERY_TASK_QUEUE", "slot1")


def test_a_queue_depth_failure_does_not_print_the_error_text(monkeypatch, capsys):
    _env(monkeypatch)
    error = ConnectionError(f"Error connecting to {URL}")
    with patch.object(queue_depth_check, "_queue_depth", side_effect=error):
        assert queue_depth_check.main() == 1
    out = capsys.readouterr().out
    assert "broker-secret-pw" not in out
    assert "ConnectionError" in out and "Could not check queue depth" in out


def test_an_in_flight_failure_does_not_print_the_error_text(monkeypatch, capsys):
    _env(monkeypatch)
    error = ConnectionError(f"Error connecting to {URL}")
    with patch.object(queue_depth_check, "_queue_depth", return_value=0):
        with patch.object(queue_depth_check, "_in_flight_count", side_effect=error):
            assert queue_depth_check.main() == 1
    out = capsys.readouterr().out
    assert "broker-secret-pw" not in out
    assert "ConnectionError" in out and "Could not check in-flight tasks" in out
