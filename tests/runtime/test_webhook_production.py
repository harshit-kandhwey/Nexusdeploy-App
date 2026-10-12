"""In production a webhook must be signed (an unsigned one can be forged by anyone who learns the URL) and must
not travel over plain http to a public host."""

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
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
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


@pytest.mark.parametrize("url", ["HTTPS://hooks.example.com/x", "Https://hooks.example.com/x", "HTTP://10.0.0.7/x"])
def test_the_scheme_is_matched_without_regard_to_case(prod, url):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", url)
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", "shh")

    assert create_app("production").config["WEBHOOK_URL"] == url


def test_an_upper_case_plain_http_scheme_to_a_public_host_is_still_refused(prod):
    prod.setattr(ProductionConfig, "WEBHOOK_URL", "HTTP://hooks.example.com/x")
    prod.setattr(ProductionConfig, "WEBHOOK_SECRET", "shh")

    with pytest.raises(RuntimeError, match="WEBHOOK_URL must be https"):
        create_app("production")
