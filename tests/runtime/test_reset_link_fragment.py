"""A token in a query string lands in browser history and in proxy and access logs. In production the
account-link templates must put {token} in the URL fragment, which browsers do not send to servers."""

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


@pytest.mark.parametrize("setting", ["PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"])
def test_a_query_string_token_is_refused_in_production(prod, setting):
    prod.setattr(ProductionConfig, setting, "https://app.example.test/reset?token={token}")
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert f"{setting} must put {{token}} in the URL fragment" in str(exc.value)


@pytest.mark.parametrize("setting", ["PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"])
def test_a_fragment_token_starts_in_production(prod, setting):
    prod.setattr(ProductionConfig, setting, "https://app.example.test/reset#token={token}")
    assert create_app("production").config[setting].endswith("#token={token}")


@pytest.mark.parametrize("setting", ["PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"])
@pytest.mark.parametrize(
    "template",
    [
        "https://app.example.test/reset?token={token}#page",  # the token is still in the query string
        "https://app.example.test/reset?token={token}#token={token}",  # and again in the fragment
        "https://app.example.test/{token}#top",  # in the path
    ],
)
def test_a_token_anywhere_before_the_fragment_is_refused_in_production(prod, setting, template):
    prod.setattr(ProductionConfig, setting, template)
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert f"{setting} must put {{token}} in the URL fragment" in str(exc.value)


@pytest.mark.parametrize("setting", ["PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"])
@pytest.mark.parametrize(
    "template", ["http://app.example.test/reset#token={token}", "ftp://x/y#{token}", "//x/y#{token}"]
)
def test_a_link_to_a_public_host_must_be_https_in_production(prod, setting, template):
    prod.setattr(ProductionConfig, setting, template)
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    assert f"{setting} must be an https URL" in str(exc.value)


@pytest.mark.parametrize("setting", ["PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"])
@pytest.mark.parametrize(
    "template",
    [
        "http://localhost:3000/reset#token={token}",
        "http://10.0.0.7/reset#token={token}",
        "https://app.example.test/reset#token={token}",
        "https://app.example.test/reset?lang=en#token={token}",
    ],
)
def test_https_or_a_private_host_starts_in_production(prod, setting, template):
    prod.setattr(ProductionConfig, setting, template)
    assert create_app("production").config[setting] == template


def test_a_template_without_a_token_placeholder_is_left_alone(prod):
    """The email then carries the bare token (documented); the placeholder rules only apply when it is used."""
    prod.setattr(ProductionConfig, "PASSWORD_RESET_URL", "https://app.example.test/reset")
    create_app("production")
