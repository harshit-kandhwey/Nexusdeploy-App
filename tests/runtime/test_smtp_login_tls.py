"""In production, SMTP credentials must not be sent over a connection that is
not encrypted: with SMTP_USE_TLS off, the login would send the password in clear."""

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
    monkeypatch.setattr(ProductionConfig, "SMTP_USER", "mailer")
    monkeypatch.setattr(ProductionConfig, "SMTP_PASSWORD", "mail-secret")
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    return monkeypatch


def test_smtp_login_without_tls_is_refused_in_production(prod):
    prod.setattr(ProductionConfig, "SMTP_USE_TLS", False)
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert "SMTP_USER is set but SMTP_USE_TLS is off" in str(exc.value)


def test_smtp_login_with_tls_starts(prod):
    prod.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    assert create_app("production").config["EMAIL_BACKEND"] == "smtp"
