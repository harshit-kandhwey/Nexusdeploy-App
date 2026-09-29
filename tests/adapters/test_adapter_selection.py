"""X2: STORAGE_BACKEND/EMAIL_BACKEND are validated at startup, and the
factories in src/adapters/*/__init__.py build and cache the right adapter."""

import pytest

from src import create_app
from src.adapters.email import get_email_backend
from src.adapters.email.console import ConsoleEmailBackend
from src.adapters.email.smtp import SMTPEmailBackend
from src.adapters.storage import get_storage_backend
from src.adapters.storage.local import LocalStorageBackend
from src.adapters.storage.s3 import S3StorageBackend
from src.config import TestingConfig

# TestingConfig.STORAGE_BACKEND/EMAIL_BACKEND, like every other Config attribute,
# is read from the environment once at class-definition (import) time, so a test
# patches the class attribute directly rather than monkeypatch.setenv (see
# test_production_secrets.py for the same pattern on SECRET_KEY).


@pytest.mark.parametrize("raw", ["s33", "azure", "gcs"])
def test_invalid_storage_backend_fails_startup(monkeypatch, raw):
    monkeypatch.setattr(TestingConfig, "STORAGE_BACKEND", raw)

    with pytest.raises(RuntimeError, match="STORAGE_BACKEND"):
        create_app("testing")


@pytest.mark.parametrize("raw", ["smtps", "ses", "sendgrid"])
def test_invalid_email_backend_fails_startup(monkeypatch, raw):
    monkeypatch.setattr(TestingConfig, "EMAIL_BACKEND", raw)

    with pytest.raises(RuntimeError, match="EMAIL_BACKEND"):
        create_app("testing")


def test_default_storage_backend_is_local(app):
    with app.app_context():
        assert isinstance(get_storage_backend(), LocalStorageBackend)


def test_default_email_backend_is_console(app):
    with app.app_context():
        assert isinstance(get_email_backend(), ConsoleEmailBackend)


def test_storage_backend_is_cached_on_the_app(app):
    with app.app_context():
        assert get_storage_backend() is get_storage_backend()


def test_email_backend_is_cached_on_the_app(app):
    with app.app_context():
        assert get_email_backend() is get_email_backend()


def test_s3_storage_backend_selected_by_config(monkeypatch):
    monkeypatch.setattr(TestingConfig, "STORAGE_BACKEND", "s3")
    app = create_app("testing")
    with app.app_context():
        assert isinstance(get_storage_backend(), S3StorageBackend)


def test_smtp_email_backend_selected_by_config(monkeypatch):
    monkeypatch.setattr(TestingConfig, "EMAIL_BACKEND", "smtp")
    app = create_app("testing")
    with app.app_context():
        assert isinstance(get_email_backend(), SMTPEmailBackend)


def test_s3_storage_backend_gets_circuit_breaker_settings_from_config(monkeypatch):
    monkeypatch.setattr(TestingConfig, "STORAGE_BACKEND", "s3")
    monkeypatch.setattr(TestingConfig, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 3)
    monkeypatch.setattr(TestingConfig, "CIRCUIT_BREAKER_OPEN_SECONDS", 30)
    app = create_app("testing")
    with app.app_context():
        backend = get_storage_backend()
    assert backend._cb_threshold == 3
    assert backend._cb_open_seconds == 30


def test_smtp_email_backend_gets_circuit_breaker_settings_from_config(monkeypatch):
    monkeypatch.setattr(TestingConfig, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(TestingConfig, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 3)
    monkeypatch.setattr(TestingConfig, "CIRCUIT_BREAKER_OPEN_SECONDS", 30)
    app = create_app("testing")
    with app.app_context():
        backend = get_email_backend()
    assert backend._cb_threshold == 3
    assert backend._cb_open_seconds == 30
