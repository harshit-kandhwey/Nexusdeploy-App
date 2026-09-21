import importlib.util
from pathlib import Path

import pytest

CONF = Path(__file__).resolve().parent.parent / "gunicorn.conf.py"
VARS = ("WEB_CONCURRENCY", "GUNICORN_THREADS", "GUNICORN_TIMEOUT", "GUNICORN_GRACEFUL_TIMEOUT")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in VARS:
        monkeypatch.delenv(name, raising=False)
    # gunicorn.conf.py defaults this variable at import. setenv-then-delenv makes
    # monkeypatch remove it again at teardown, so it cannot leak into other tests
    # (the /metrics endpoint changes behaviour when it is set).
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "unused")
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR")


def load():
    """Execute gunicorn.conf.py the way gunicorn does, and return its namespace."""
    spec = importlib.util.spec_from_file_location("gunicorn_conf_under_test", CONF)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults_are_the_values_the_image_always_shipped():
    conf = load()

    assert (conf.workers, conf.threads, conf.timeout, conf.graceful_timeout) == (2, 2, 120, 30)
    assert conf.worker_class == "gthread"
    assert conf.bind == "0.0.0.0:5000"


def test_environment_overrides(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "5")
    monkeypatch.setenv("GUNICORN_THREADS", "8")
    monkeypatch.setenv("GUNICORN_TIMEOUT", "300")
    monkeypatch.setenv("GUNICORN_GRACEFUL_TIMEOUT", "45")

    conf = load()

    assert (conf.workers, conf.threads, conf.timeout, conf.graceful_timeout) == (5, 8, 300, 45)


@pytest.mark.parametrize("value", ["", "  "])
def test_blank_falls_back_to_the_default(monkeypatch, value):
    monkeypatch.setenv("WEB_CONCURRENCY", value)

    assert load().workers == 2


@pytest.mark.parametrize("value", ["abc", "0", "-1", "2.5"])
def test_invalid_values_stop_the_boot(monkeypatch, value):
    monkeypatch.setenv("WEB_CONCURRENCY", value)

    with pytest.raises(RuntimeError, match="WEB_CONCURRENCY"):
        load()


def test_every_invalid_value_is_reported_at_once(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "0")
    monkeypatch.setenv("GUNICORN_THREADS", "many")
    monkeypatch.setenv("GUNICORN_GRACEFUL_TIMEOUT", "-5")

    with pytest.raises(RuntimeError) as exc:
        load()

    message = str(exc.value)
    assert "WEB_CONCURRENCY" in message and "GUNICORN_THREADS" in message and "GUNICORN_GRACEFUL_TIMEOUT" in message


def test_the_control_socket_is_off_so_a_read_only_home_causes_no_error():
    assert load().control_socket_disable is True
