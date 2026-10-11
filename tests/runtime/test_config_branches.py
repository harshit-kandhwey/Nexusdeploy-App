"""Configuration refusals and branches that no test reached."""

import pytest

from src import create_app
from src.config import parse_jwt_signing_keys, redact_url

GOOD = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"


def test_a_typo_in_scan_backend_is_named_at_startup(monkeypatch):
    monkeypatch.setenv("SCAN_BACKEND", "clamva")
    from src.config import TestingConfig

    monkeypatch.setattr(TestingConfig, "SCAN_BACKEND", "clamva")
    with pytest.raises(RuntimeError) as exc:
        create_app("testing")
    assert "SCAN_BACKEND must be 'none' or 'clamav'" in str(exc.value)


def test_a_retired_key_entry_with_an_empty_secret_is_refused():
    retired, errors = parse_jwt_signing_keys({"JWT_RETIRED_SIGNING_KEYS": "old="}, "primary", GOOD)
    assert retired == {} and "both non-empty" in errors[0]


def test_a_weak_retired_key_is_refused_in_production_only():
    environ = {"JWT_RETIRED_SIGNING_KEYS": "old=short"}
    retired, errors = parse_jwt_signing_keys(environ, "primary", GOOD, production=True)
    assert retired == {} and errors
    retired, errors = parse_jwt_signing_keys(environ, "primary", GOOD, production=False)
    assert retired == {"old": "short"} and errors == []


def test_an_unparseable_url_is_masked_whole():
    assert redact_url("redis://[::1") == "<unparseable>"
    assert redact_url("redis://:pw@host:6379/0") == "redis://:***@host:6379/0"


def test_metrics_uses_the_multiprocess_registry_when_a_directory_is_set(app, tmp_path, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    app.config["METRICS_PORT"] = None
    response = app.test_client().get("/metrics")
    assert response.status_code == 200
    assert b"celery_queue_metrics_up" in response.data
