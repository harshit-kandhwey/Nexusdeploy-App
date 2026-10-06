"""In production a webhook must be signed (an unsigned one can be forged by anyone who learns the URL) and must
not travel over plain http to a public host."""

import pytest

from src import create_app
from src.config import ProductionConfig

GOOD_SECRET = "a" * 32 + "1b2c3d4e"
GOOD_JWT = "z" * 32 + "9y8x7w6v"


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", GOOD_SECRET)
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", GOOD_JWT)
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    return monkeypatch


def test_a_webhook_url_without_a_secret_stops_production_startup(prod):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", "https://hooks.example.com/x")
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", None)

    with pytest.raises(RuntimeError, match="WEBHOOK_SECRET is required"):
        create_app("production")


def test_plain_http_to_a_public_host_stops_production_startup(prod):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", "http://hooks.example.com/x")
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", "shh")

    with pytest.raises(RuntimeError, match="WEBHOOK_URL must be https"):
        create_app("production")


@pytest.mark.parametrize("url", ["https://hooks.example.com/x", "http://10.0.0.7:8080/x"])
def test_a_signed_https_or_private_http_webhook_starts(prod, url):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", url)
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", "shh")

    assert create_app("production").config["WEBHOOK_URL"] == url


def test_no_webhook_configured_starts(prod):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", None)
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", None)

    assert create_app("production").config["WEBHOOK_URL"] is None
