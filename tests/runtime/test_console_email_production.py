"""Production must not use the console email backend: it logs email content."""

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
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    return monkeypatch


def test_console_email_is_refused_in_production(prod):
    prod.setattr(ProductionConfig, "EMAIL_BACKEND", "console")
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert "EMAIL_BACKEND=console is not allowed in production" in str(exc.value)


def test_showing_the_email_body_is_refused_in_production(prod):
    prod.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    prod.setattr(ProductionConfig, "CONSOLE_EMAIL_SHOW_BODY", True)
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert "CONSOLE_EMAIL_SHOW_BODY is not allowed in production" in str(exc.value)
