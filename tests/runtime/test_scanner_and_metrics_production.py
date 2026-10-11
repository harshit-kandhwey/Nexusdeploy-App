"""Production must scan uploads and must keep /metrics on an internal port."""

import pytest

from src import create_app
from src.config import ProductionConfig

GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"


@pytest.fixture
def prod(monkeypatch, production_redis):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", GOOD_SECRET)
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", GOOD_JWT)
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    return monkeypatch


def test_the_no_op_scanner_is_refused_in_production(prod):
    prod.setattr(ProductionConfig, "SCAN_BACKEND", "none")
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert "SCAN_BACKEND=none is not allowed in production" in str(exc.value)


def test_metrics_without_an_internal_port_is_refused_in_production(prod):
    prod.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    prod.delenv("METRICS_PORT")
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert "METRICS_PORT is required in production" in str(exc.value)


def test_clamav_and_an_internal_metrics_port_start(prod):
    prod.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    assert create_app("production").config["SCAN_BACKEND"] == "clamav"
