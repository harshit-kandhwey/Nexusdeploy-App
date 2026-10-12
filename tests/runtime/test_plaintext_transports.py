"""SA-13: production refuses plaintext transports to hosts that are not private.

redis:// (Redis, the Celery broker and result backend, the rate-limit store), SMTP without STARTTLS and clamd
(which has no TLS at all) carry tokens, message bodies and uploaded files; on a public address they must not be
used in clear. A private address, a loopback address, a bare service name or a private DNS suffix is allowed.
"""

import pytest

from src import create_app
from src.config import ProductionConfig

GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"
PUBLIC_REDIS = "redis://:pw@cache.example.com:6379/0"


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


def _startup_error():
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    return str(exc.value)


@pytest.mark.parametrize(
    "host",
    [
        None,
        "",
        "localhost",
        "127.0.0.1",
        "::1",
        "10.0.0.5",
        "192.168.1.1",
        "172.16.0.3",
        "fd00::1",
        "redis",
        "Redis",
        "redis.internal",
        "redis.prod.svc",
        "redis.prod.svc.cluster.local",
        "cache.corp.lan",
        "cache.internal.",
    ],
)
def test_private_hosts(host):
    from src.utils.network import host_is_private

    assert host_is_private(host) is True


@pytest.mark.parametrize(
    "host",
    [
        "8.8.8.8",
        "cache.example.com",
        "abc.0001.use1.cache.amazonaws.com",
        "2001:4860:4860::8888",
        "internal.example.com",
    ],
)
def test_public_hosts(host):
    from src.utils.network import host_is_private

    assert host_is_private(host) is False


@pytest.mark.parametrize("name", ["REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"])
def test_redis_in_clear_to_a_public_host_is_refused_by_name(prod, name):
    prod.setattr(ProductionConfig, name, PUBLIC_REDIS)

    message = _startup_error()

    assert f"  - {name} uses redis:// to a host that is not private" in message
    assert "rediss://" in message


def test_the_rate_limit_store_is_checked_too(prod):
    prod.setattr(ProductionConfig, "RATELIMIT_STORAGE_URI", PUBLIC_REDIS)

    assert "  - RATELIMIT_REDIS_URL uses redis:// to a host that is not private" in _startup_error()


def test_the_scheme_is_matched_without_regard_to_case(prod):
    prod.setattr(ProductionConfig, "REDIS_URL", "REDIS://:pw@cache.example.com:6379/0")

    assert "REDIS_URL uses redis://" in _startup_error()


@pytest.mark.parametrize("name", ["REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND", "RATELIMIT_STORAGE_URI"])
def test_tls_to_a_public_host_is_allowed(prod, name):
    prod.setattr(ProductionConfig, name, "rediss://:pw@cache.example.com:6380/0")

    create_app("production")


@pytest.mark.parametrize(
    "url",
    [
        "redis://:pw@10.0.3.4:6379/0",
        "redis://:pw@redis:6379/0",
        "redis://:pw@redis.prod.svc.cluster.local:6379/0",
        "redis://localhost:6379/0",
        "unix:///var/run/redis.sock",
    ],
)
def test_clear_redis_to_a_private_address_is_allowed(prod, url):
    prod.setattr(ProductionConfig, "REDIS_URL", url)
    # The rate limiter's own storage library names a socket "redis+unix://", not "unix://": handing it the
    # plain form fails when this test runs on its own, and only passed in the full suite by order.
    limiter_url = url.replace("unix://", "redis+unix://", 1) if url.startswith("unix://") else url
    prod.setattr(ProductionConfig, "RATELIMIT_STORAGE_URI", limiter_url)

    create_app("production")


def test_every_plaintext_redis_variable_is_reported_at_once(prod):
    for name in ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
        prod.setattr(ProductionConfig, name, PUBLIC_REDIS)

    message = _startup_error()

    assert all(f"  - {name} uses redis://" in message for name in ("REDIS_URL", "CELERY_BROKER_URL"))
    assert "  - CELERY_RESULT_BACKEND uses redis://" in message


def test_smtp_without_tls_to_a_public_relay_is_refused_by_name(prod):
    prod.setattr(ProductionConfig, "SMTP_HOST", "smtp.example.com")
    prod.setattr(ProductionConfig, "SMTP_USE_TLS", False)

    assert "SMTP_USE_TLS is off and SMTP_HOST is not a private host" in _startup_error()


def test_smtp_with_tls_to_a_public_relay_is_allowed(prod):
    prod.setattr(ProductionConfig, "SMTP_HOST", "smtp.example.com")

    create_app("production")


def test_smtp_without_tls_to_a_private_relay_is_allowed(prod):
    prod.setattr(ProductionConfig, "SMTP_HOST", "10.0.0.25")
    prod.setattr(ProductionConfig, "SMTP_USE_TLS", False)

    create_app("production")


def test_clamd_on_a_public_host_is_refused_by_name(prod):
    prod.setattr(ProductionConfig, "CLAMAV_HOST", "clamav.example.com")

    assert "CLAMAV_HOST must be a private address or service name" in _startup_error()


@pytest.mark.parametrize("host", ["clamav", "10.2.0.9", "clamav.scan.svc.cluster.local", "localhost"])
def test_clamd_on_a_private_host_is_allowed(prod, host):
    prod.setattr(ProductionConfig, "CLAMAV_HOST", host)

    create_app("production")


def test_outside_production_nothing_is_refused(monkeypatch):
    monkeypatch.setenv("METRICS_PORT", "9100")
    monkeypatch.setattr("src.config.TestingConfig.CELERY_BROKER_URL", PUBLIC_REDIS)
    monkeypatch.setattr("src.config.TestingConfig.SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr("src.config.TestingConfig.CLAMAV_HOST", "clamav.example.com")

    create_app("testing")


def test_link_local_counts_as_private_for_redis_but_not_for_plain_http():
    """The rules differ on purpose: Redis on a link-local address is local; a webhook there is the metadata endpoint."""
    from src.utils.network import host_is_private, plain_http_allowed

    assert host_is_private("169.254.169.254") is True
    assert host_is_private("fe80::1") is True
    assert plain_http_allowed("http://169.254.169.254/") is False
    assert plain_http_allowed("http://[fe80::1]/") is False
