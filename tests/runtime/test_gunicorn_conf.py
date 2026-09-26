import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

CONF = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
VARS = (
    "WEB_CONCURRENCY",
    "GUNICORN_THREADS",
    "GUNICORN_TIMEOUT",
    "GUNICORN_GRACEFUL_TIMEOUT",
    "LOG_LEVEL",
    "LOG_FORMAT",
)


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


# ── logging (K1) ─────────────────────────────────────────────────────────────


def test_logging_defaults_leave_gunicorns_own_format():
    conf = load()

    assert conf.loglevel == "info"
    assert not hasattr(conf, "logconfig_dict")


def test_log_level_is_passed_to_gunicorn(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "WARNING")

    assert load().loglevel == "warning"


def test_invalid_logging_values_stop_the_boot(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "loud")
    monkeypatch.setenv("LOG_FORMAT", "xml")

    with pytest.raises(RuntimeError) as raised:
        load()

    assert "LOG_LEVEL" in str(raised.value) and "LOG_FORMAT" in str(raised.value)


def test_json_format_makes_gunicorns_own_lines_json(monkeypatch):
    """Applies the config in a fresh interpreter (dictConfig is global) and reads what reaches stdout."""
    monkeypatch.setenv("LOG_FORMAT", "json")
    code = (
        "import importlib.util, logging.config\n"
        f"spec = importlib.util.spec_from_file_location('c', r'{CONF}')\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "logging.config.dictConfig(m.logconfig_dict)\n"
        "logging.getLogger('gunicorn.access').info('GET /live 200')\n"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    entry = json.loads(result.stdout.strip())
    assert (entry["level"], entry["logger"], entry["message"]) == ("INFO", "gunicorn.access", "GET /live 200")
