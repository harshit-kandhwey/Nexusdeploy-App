"""SA-03: in production the application's own database connection uses TLS the engine enforces.

Before this a DATABASE_URL without sslmode (or with sslmode=prefer) passed the startup check and libpq then
connected with its own default, ``prefer``, which falls back to a clear connection when TLS is refused or
stripped. Production now refuses those, and hands the validated mode to the driver as a connect argument.
"""

from unittest.mock import patch

import pytest

from src import create_app
from src.config import DevelopmentConfig, ProductionConfig
from src.extensions import db

GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"
URL = "postgresql://app:pw@db.example.com:5432/app"


@pytest.fixture
def prod(monkeypatch, production_redis):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", GOOD_SECRET)
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", GOOD_JWT)
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", URL + "?sslmode=require")
    monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    monkeypatch.delenv("DB_SSLMODE", raising=False)
    return monkeypatch


def _startup_error():
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    return str(exc.value)


def test_a_url_without_sslmode_is_refused(prod):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", URL)

    message = _startup_error()

    assert "the sslmode parameter of DATABASE_URL is required in production" in message
    assert "require" in message


@pytest.mark.parametrize("mode", ["prefer", "PREFER"])
def test_prefer_in_the_url_is_refused_by_name(prod, mode):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", f"{URL}?sslmode={mode}")

    message = _startup_error()

    assert "the sslmode parameter of DATABASE_URL must be require, verify-ca or verify-full in production" in message


def test_prefer_in_db_sslmode_is_refused_by_name(prod):
    prod.setenv("DB_SSLMODE", "prefer")

    assert "DB_SSLMODE must be require, verify-ca or verify-full in production" in _startup_error()


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_a_strong_mode_in_the_url_starts_and_is_enforced_on_the_engine(prod, mode):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", f"{URL}?sslmode={mode}")

    app = create_app("production")

    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"]["connect_args"] == {"sslmode": mode}


def test_db_sslmode_supplies_the_mode_when_the_url_has_none(prod):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", URL)
    prod.setenv("DB_SSLMODE", "verify-full")

    app = create_app("production")

    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"]["connect_args"] == {"sslmode": "verify-full"}


def test_the_pool_options_are_kept_beside_the_connect_argument(prod):
    prod.setenv("DB_POOL_SIZE", "7")

    options = create_app("production").config["SQLALCHEMY_ENGINE_OPTIONS"]

    assert options["pool_size"] == 7 and options["connect_args"] == {"sslmode": "require"}


def test_the_driver_is_called_with_the_validated_mode(prod):
    # The mode comes from DB_SSLMODE only, so it reaches the driver through the connect argument, not the URL.
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", URL)
    prod.setenv("DB_SSLMODE", "verify-full")
    app = create_app("production")

    with patch("psycopg2.connect") as connect, app.app_context():
        try:
            db.engine.raw_connection()
        except Exception:  # the mock is not a real connection; only the call's arguments matter here
            pass

    assert connect.call_args.kwargs["sslmode"] == "verify-full"


def test_sqlite_in_production_is_unchanged(prod):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")

    app = create_app("production")

    assert "connect_args" not in app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {})


def test_outside_production_nothing_is_required_or_forced(monkeypatch):
    monkeypatch.setattr(DevelopmentConfig, "SQLALCHEMY_DATABASE_URI", URL)

    app = create_app("development")

    assert "connect_args" not in app.config["SQLALCHEMY_ENGINE_OPTIONS"]
