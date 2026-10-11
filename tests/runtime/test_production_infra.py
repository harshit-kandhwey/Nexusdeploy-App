"""Production refuses the settings that only make sense on a developer machine.

The Redis addresses and the S3 bucket have no fallback there, and the database connection must use TLS.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src import create_app
from src.config import ProductionConfig, resolve_s3_settings, resolve_sslmode

REPO_ROOT = Path(__file__).resolve().parents[2]
GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", GOOD_SECRET)
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", GOOD_JWT)
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
    monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
    monkeypatch.setattr(ProductionConfig, "REDIS_URL", "redis://:pw@redis.internal:6379/0")
    monkeypatch.setattr(ProductionConfig, "CELERY_BROKER_URL", "redis://:pw@redis.internal:6379/0")
    monkeypatch.setattr(ProductionConfig, "CELERY_RESULT_BACKEND", "redis://:pw@redis.internal:6379/0")
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
    monkeypatch.delenv("DB_SSLMODE", raising=False)
    return monkeypatch


def _startup_error():
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    return str(exc.value)


def test_a_complete_production_environment_starts(prod):
    assert create_app("production").config["ENV"] == "production"


@pytest.mark.parametrize("name", ["REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"])
def test_a_missing_redis_address_is_refused(prod, name):
    prod.setattr(ProductionConfig, name, None)
    assert f"  - {name}" in _startup_error()


def test_production_has_no_redis_fallback_in_its_defaults():
    names = ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND", "RATELIMIT_REDIS_URL")
    env = {k: v for k, v in os.environ.items() if k not in names}
    code = (
        "from src.config import ProductionConfig as P, TestingConfig as T; "
        "print(P.REDIS_URL, P.CELERY_BROKER_URL, P.CELERY_RESULT_BACKEND, T.REDIS_URL)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["None", "None", "None", "redis://localhost:6379/15"]


def test_development_keeps_its_local_redis_fallback():
    from src.config import DevelopmentConfig

    assert DevelopmentConfig.REDIS_URL


@pytest.mark.parametrize("mode", ["disable", "allow", "DISABLE"])
def test_a_database_without_tls_is_refused_through_db_sslmode(prod, mode):
    prod.setenv("DB_SSLMODE", mode)
    assert "DB_SSLMODE must not be disable or allow in production" in _startup_error()


def test_a_database_without_tls_is_refused_through_the_url(prod):
    prod.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "postgresql://u:p@db/app?sslmode=disable")
    assert "sslmode parameter of DATABASE_URL must not be disable or allow in production" in _startup_error()


@pytest.mark.parametrize("mode", ["prefer", "require", "verify-ca", "verify-full"])
def test_a_database_with_tls_starts(prod, mode):
    prod.setenv("DB_SSLMODE", mode)
    create_app("production")


def test_resolve_sslmode_refuses_only_in_production():
    assert resolve_sslmode({"DB_SSLMODE": "disable"}, None) == ("disable", None)
    mode, error = resolve_sslmode({"DB_SSLMODE": "allow"}, None, production=True)
    assert mode is None and error == "DB_SSLMODE must not be disable or allow in production"
    assert resolve_sslmode({}, "postgresql://h/d", production=True) == ("require", None)
    assert resolve_sslmode({"DB_SSLMODE": "verify-full"}, None, production=True) == ("verify-full", None)


def test_the_s3_bucket_must_be_named_in_production(prod):
    prod.setattr(ProductionConfig, "STORAGE_BACKEND", "s3")
    prod.setattr(ProductionConfig, "STORAGE_S3_BUCKET", None)
    assert "STORAGE_S3_BUCKET is required in production when STORAGE_BACKEND=s3" in _startup_error()


def test_a_named_s3_bucket_starts(prod):
    prod.setattr(ProductionConfig, "STORAGE_BACKEND", "s3")
    prod.setattr(ProductionConfig, "STORAGE_S3_BUCKET", "acme-prod-attachments")
    assert create_app("production").config["STORAGE_S3_BUCKET"] == "acme-prod-attachments"


def test_the_local_backend_needs_no_bucket(prod):
    prod.setattr(ProductionConfig, "STORAGE_S3_BUCKET", None)
    create_app("production")


def test_the_bucket_default_exists_only_outside_production():
    assert resolve_s3_settings({}) == ("us-east-1", "nexusdeploy-attachments")
    assert resolve_s3_settings({}, default_bucket=None) == ("us-east-1", None)
    assert resolve_s3_settings({"S3_BUCKET": "legacy"}, default_bucket=None)[1] == "legacy"
