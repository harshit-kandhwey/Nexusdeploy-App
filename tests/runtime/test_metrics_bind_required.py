"""SA-24: the internal metrics server is unauthenticated, so in production its bind address must be explicit.

Two copies of the rule exist (create_app, for every process, and gunicorn.conf.py, for the master that serves
the port); the last test keeps them in agreement.
"""

import importlib.util
from pathlib import Path

import pytest

from src import create_app
from src.config import ProductionConfig, environment_name

CONF = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("METRICS_PORT", "METRICS_BIND", "ENV"):
        monkeypatch.delenv(name, raising=False)
    # gunicorn.conf.py defaults this variable at import; setenv-then-delenv makes monkeypatch remove it at teardown.
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "unused")
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR")


@pytest.fixture
def prod(monkeypatch, production_redis):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", GOOD_SECRET)
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", GOOD_JWT)
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    return monkeypatch


def _load_conf():
    spec = importlib.util.spec_from_file_location("gunicorn_conf_bind_under_test", CONF)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_production_refuses_an_unset_bind_address(prod):
    with pytest.raises(RuntimeError) as raised:
        create_app("production")

    assert "METRICS_BIND is required in production when METRICS_PORT is set" in str(raised.value)


def test_production_refuses_a_blank_bind_address(prod):
    prod.setenv("METRICS_BIND", "  ")

    with pytest.raises(RuntimeError, match="METRICS_BIND is required in production"):
        create_app("production")


def test_production_starts_with_an_explicit_bind_address(prod):
    prod.setenv("METRICS_BIND", "10.1.2.3")

    assert create_app("production").config["METRICS_PORT"] == 9100


def test_outside_production_the_bind_address_stays_optional(monkeypatch):
    monkeypatch.setenv("METRICS_PORT", "9100")

    assert create_app("testing").config["METRICS_PORT"] == 9100


def test_the_gunicorn_master_refuses_an_unset_bind_address_in_production(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("METRICS_PORT", "9100")

    with pytest.raises(RuntimeError, match="METRICS_BIND is required in production when METRICS_PORT is set"):
        _load_conf()


def test_an_unset_env_counts_as_production_for_the_master(monkeypatch):
    monkeypatch.setenv("METRICS_PORT", "9100")

    with pytest.raises(RuntimeError, match="METRICS_BIND is required in production"):
        _load_conf()


def test_the_master_accepts_an_explicit_bind_address_in_production(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "10.1.2.3")

    assert _load_conf().read_metrics_bind({"ENV": "production", "METRICS_BIND": "10.1.2.3"}) == ("10.1.2.3", None)


def test_the_master_keeps_every_interface_as_the_non_production_default(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("METRICS_PORT", "9100")

    conf = _load_conf()

    assert conf._metrics_bind == "0.0.0.0"  # nosec B104


def test_without_a_metrics_port_the_master_needs_no_bind_address(monkeypatch):
    monkeypatch.setenv("ENV", "production")

    assert _load_conf()._metrics_port is None


@pytest.mark.parametrize("env", [None, "", "  ", "production", "development", "testing", "default", "staging"])
def test_both_copies_of_the_rule_agree(monkeypatch, env):
    """create_app treats exactly config_name == 'production' as production, and entrypoints derive that name from
    ENV with environment_name(): the master must reach the same verdict from the same ENV."""
    if env is None:
        monkeypatch.delenv("ENV", raising=False)
    else:
        monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("METRICS_PORT", "9100")
    app_requires_it = environment_name() == "production"

    try:
        _load_conf()
        master_requires_it = False
    except RuntimeError as exc:
        assert "METRICS_BIND is required in production" in str(exc)
        master_requires_it = True

    assert master_requires_it == app_requires_it
