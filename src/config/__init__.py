"""
Settings, split by concern into this package's modules (db, celery, auth, obs,
cache) and assembled here into the Config classes Flask reads. Every name that
used to live in the single config.py is still importable as `from .config
import X` — this file re-exports them — so nothing outside this package
changed when it moved.
"""

import atexit
import os
import secrets
import shutil
import tempfile
from datetime import timedelta

from ..version import __version__
from .auth import (
    MIN_SECRET_LENGTH,
    PRODUCTION_MIN_BCRYPT_ROUNDS,
    parse_jwt_signing_keys,
    parse_security_options,
    secret_problems,
)
from .cache import _get_ratelimit_redis_url
from .celery import parse_celery_options
from .db import is_disposable_test_database, parse_engine_options, resolve_app_sslmode, resolve_sslmode
from .env import ENV_DEFAULTS, parse_env_settings
from .obs import _get_cors_origins, parse_metrics_port, parse_trusted_proxy_count, redact_url
from .secret_files import resolve_file_secrets
from .storage import resolve_s3_settings

# Before any Config class below reads os.environ at import time.
resolve_file_secrets(os.environ)

__all__ = [
    "MIN_SECRET_LENGTH",
    "PRODUCTION_MIN_BCRYPT_ROUNDS",
    "parse_jwt_signing_keys",
    "parse_security_options",
    "secret_problems",
    "parse_celery_options",
    "is_disposable_test_database",
    "parse_engine_options",
    "resolve_app_sslmode",
    "resolve_sslmode",
    "resolve_file_secrets",
    "parse_metrics_port",
    "parse_trusted_proxy_count",
    "redact_url",
    "resolve_s3_settings",
    "ENV_DEFAULTS",
    "parse_env_settings",
    "Config",
    "DevelopmentConfig",
    "ProductionConfig",
    "TestingConfig",
    "config",
    "environment_name",
]


def _env_flag(name, default=False):
    """Read a boolean from the environment. Empty/unset falls back to default."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class _PrivateTempDirectory:
    """
    A class attribute whose value is a fresh private directory, made on first read and removed when the process
    exits. Lazy, so importing the configuration (a production process does) creates nothing.
    """

    def __init__(self, prefix):
        self._prefix = prefix
        self._path = None

    def __get__(self, instance, owner=None):
        if self._path is None:
            self._path = tempfile.mkdtemp(prefix=self._prefix)
            atexit.register(shutil.rmtree, self._path, ignore_errors=True)
        return self._path


class Config:
    """Base configuration"""

    SECRET_KEY = os.environ.get("SECRET_KEY")

    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or "sqlite:///dev.db"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ECHO = False

    REDIS_URL = os.environ.get("REDIS_URL") or "redis://localhost:6379/0"

    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL") or "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND") or "redis://localhost:6379/0"

    # Per-slot queue name in a blue-green deployment (the orchestrator sets
    # this to a name that already carries the slot suffix, e.g. "tasks-blue")
    # — "celery" is Celery's own built-in default, used everywhere this isn't
    # set (local dev, tests, dev environment). See
    # Ephemeral-Deploy's docs/design-decisions.md#per-slot-celery-queues-close-the-worker-version-skew-gap.
    CELERY_TASK_QUEUE = os.environ.get("CELERY_TASK_QUEUE") or "celery"

    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or os.environ.get("SECRET_KEY")
    # The kid embedded in every token this instance signs. Rotate by changing this (and
    # JWT_SECRET_KEY) together while moving the old pair into JWT_RETIRED_SIGNING_KEYS — see
    # config/auth.py's parse_jwt_signing_keys.
    JWT_SECRET_KEY_ID = os.environ.get("JWT_SECRET_KEY_ID") or "primary"
    # Pinned rather than left to the library default, so the accepted signing
    # algorithm is a stated decision: a token signed with any other one is rejected.
    JWT_ALGORITHM = "HS256"
    JWT_DECODE_ALGORITHMS = ["HS256"]
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=1)
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(days=30)

    # Integer settings and STORAGE_S3_SSE below hold only their defaults (config/env.py); create_app reads the
    # environment, so a bad value is reported by name at startup instead of failing at import.

    # Object storage: STORAGE_BACKEND selects the adapter (src/adapters/storage/).
    # "local" needs nothing else; "s3" also reads STORAGE_S3_REGION/STORAGE_S3_BUCKET
    # below and, optionally, S3_ENDPOINT_URL for an S3-compatible service (MinIO, R2, ...).
    STORAGE_BACKEND = (os.environ.get("STORAGE_BACKEND") or "local").strip().lower()
    STORAGE_LOCAL_ROOT = os.environ.get("STORAGE_LOCAL_ROOT") or "./var/storage"
    STORAGE_S3_REGION, STORAGE_S3_BUCKET = resolve_s3_settings(os.environ)
    S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL") or None
    # Optional: ask S3 to encrypt each upload (AES256, aws:kms or aws:kms:dsse), with an explicit KMS key for aws:kms.
    STORAGE_S3_SSE = ENV_DEFAULTS["STORAGE_S3_SSE"]
    STORAGE_S3_KMS_KEY_ID = os.environ.get("STORAGE_S3_KMS_KEY_ID") or None

    # Email: EMAIL_BACKEND selects the adapter (src/adapters/email/). "console"
    # (the default) logs instead of sending, so dev and tests need no SMTP server.
    EMAIL_BACKEND = (os.environ.get("EMAIL_BACKEND") or "console").strip().lower()
    EMAIL_FROM_ADDR = os.environ.get("EMAIL_FROM_ADDR") or "no-reply@nexusdeploy.local"
    CONSOLE_EMAIL_SHOW_BODY = _env_flag("CONSOLE_EMAIL_SHOW_BODY", default=False)
    SMTP_HOST = os.environ.get("SMTP_HOST") or "localhost"
    SMTP_PORT = ENV_DEFAULTS["SMTP_PORT"]
    SMTP_USER = os.environ.get("SMTP_USER") or None
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD") or None
    SMTP_USE_TLS = _env_flag("SMTP_USE_TLS", default=False)

    # Malware scanning: SCAN_BACKEND selects the adapter (src/adapters/scan/).
    # "none" (the default) reports every upload clean without scanning it —
    # fine for local dev, not for a real deployment. "clamav" speaks clamd's
    # INSTREAM protocol directly (no client library needed).
    SCAN_BACKEND = (os.environ.get("SCAN_BACKEND") or "none").strip().lower()
    CLAMAV_HOST = os.environ.get("CLAMAV_HOST") or "localhost"
    CLAMAV_PORT = ENV_DEFAULTS["CLAMAV_PORT"]

    # Outbound webhook (G2, src/tasks/webhook_tasks.py). Off by default: unset WEBHOOK_URL
    # means the task is a no-op. WEBHOOK_SECRET signs the body (HMAC-SHA256) when set; an
    # unsigned webhook is legitimate for a receiver on a private network.
    WEBHOOK_URL = os.environ.get("WEBHOOK_URL") or None
    WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET") or None

    # Circuit breaker on external calls (services/circuit_breaker.py): SMTP, S3 and the
    # outbound webhook each open their own breaker after this many consecutive failures, and
    # stay open (failing fast, without attempting the call) for this many seconds.
    CIRCUIT_BREAKER_FAILURE_THRESHOLD = ENV_DEFAULTS["CIRCUIT_BREAKER_FAILURE_THRESHOLD"]
    CIRCUIT_BREAKER_OPEN_SECONDS = ENV_DEFAULTS["CIRCUIT_BREAKER_OPEN_SECONDS"]

    # Beat schedule tunables (src/tasks/scheduled_tasks.py).
    DUE_SOON_WINDOW_HOURS = ENV_DEFAULTS["DUE_SOON_WINDOW_HOURS"]
    NOTIFICATION_RETENTION_DAYS = ENV_DEFAULTS["NOTIFICATION_RETENTION_DAYS"]
    ATTACHMENT_SCAN_TIMEOUT_MINUTES = ENV_DEFAULTS["ATTACHMENT_SCAN_TIMEOUT_MINUTES"]

    # API keys (services/api_keys.py): a new key lives API_KEY_DEFAULT_DAYS unless it asks for less, never more
    # than API_KEY_MAX_DAYS.
    API_KEY_DEFAULT_DAYS = ENV_DEFAULTS["API_KEY_DEFAULT_DAYS"]
    API_KEY_MAX_DAYS = ENV_DEFAULTS["API_KEY_MAX_DAYS"]
    # Most keys one user may hold at once (not revoked, not expired); the next create is a 409.
    API_KEY_MAX_ACTIVE = ENV_DEFAULTS["API_KEY_MAX_ACTIVE"]

    # Attachments (api/v1/attachments.py): the most storage one user's uploads may add up to, and how many
    # uploads they may make in an hour. Open registration plus 25 MB a file would otherwise let one
    # account fill the storage.
    # /health runs a database query and a Redis ping for any caller, so it is limited per client address and
    # its answer is reused for a few seconds (0 turns the reuse off). Probes poll every few seconds at most.
    HEALTH_RATE_LIMIT = "60 per minute"
    HEALTH_CACHE_SECONDS = ENV_DEFAULTS["HEALTH_CACHE_SECONDS"]
    # /ready runs the same checks plus the migration revision, also for any caller: its answer, a failing one
    # included, is reused for this many seconds per process (0 turns the reuse off). /live touches nothing.
    READY_CACHE_SECONDS = ENV_DEFAULTS["READY_CACHE_SECONDS"]

    ATTACHMENT_QUOTA_BYTES = ENV_DEFAULTS["ATTACHMENT_QUOTA_BYTES"]
    ATTACHMENT_UPLOADS_PER_HOUR = ENV_DEFAULTS["ATTACHMENT_UPLOADS_PER_HOUR"]

    # Password reset and email verification (services/account_tokens.py). The URL settings are
    # optional templates with a {token} placeholder pointing at the front end's page; unset, the
    # email carries the bare token.
    PASSWORD_RESET_TTL_SECONDS = ENV_DEFAULTS["PASSWORD_RESET_TTL_SECONDS"]
    EMAIL_VERIFICATION_TTL_SECONDS = ENV_DEFAULTS["EMAIL_VERIFICATION_TTL_SECONDS"]
    PASSWORD_RESET_URL = os.environ.get("PASSWORD_RESET_URL") or None
    EMAIL_VERIFICATION_URL = os.environ.get("EMAIL_VERIFICATION_URL") or None
    # The page that finishes a registration: where the emailed link points (with {token}).
    REGISTRATION_URL = os.environ.get("REGISTRATION_URL") or None

    # flask-limiter >= 3 reads RATELIMIT_STORAGE_URI. The old RATELIMIT_STORAGE_URL
    # spelling was dropped in 4.x, where it is silently ignored — the limiter then
    # falls back to in-memory storage, making every limit per-gunicorn-worker and
    # resetting it on restart. Redis-backed storage is what makes limits global.
    RATELIMIT_STORAGE_URI = _get_ratelimit_redis_url()

    # A Redis blip must not 500 every request. With swallow_errors the limiter
    # logs the storage failure and allows the request through (fail-open on
    # rate limiting, not on auth) instead of raising.
    RATELIMIT_SWALLOW_ERRORS = True

    CORS_ORIGINS = _get_cors_origins()

    # Swagger UI at /apidocs. On by default for dev/testing; ProductionConfig
    # turns it off unless ENABLE_SWAGGER is explicitly set, so a staging demo
    # can still expose it without a code change.
    ENABLE_SWAGGER = _env_flag("ENABLE_SWAGGER", default=True)

    # Minimum length of a password being set (registration confirm, reset confirm, change). A password set under an
    # older, lower minimum still works: login does not apply it. The 72-byte ceiling is enforced in the API layer:
    # bcrypt silently truncates beyond 72 bytes, so a longer passphrase would give a false sense of strength.
    MIN_PASSWORD_LENGTH = 12

    # A build stamp (the VERSION variable, set by the image build) wins; the Dockerfile's own placeholder
    # "unknown" and a blank count as no stamp, and the version then comes from src/version.py.
    VERSION = (os.environ.get("VERSION") or "").strip()
    if VERSION in ("", "unknown"):
        VERSION = __version__

    # Enabled per-config below; deployed dev must not run with DEBUG on.
    DEBUG = False
    TESTING = False


class DevelopmentConfig(Config):
    """
    Development configuration.
    Safe fallback values so the app starts without any environment setup.
    The signing keys fall back to a random per-process value, not a literal.

    DEBUG and SQLALCHEMY_ECHO are off unless FLASK_DEBUG or SQLALCHEMY_ECHO is set: a
    *deployed* dev environment also loads this config (an orchestrator can set
    ENV=development there). SQLALCHEMY_ECHO logs every statement with its bind
    parameters — bcrypt hashes and emails — and the log aggregator retains it.
    """

    DEBUG = _env_flag("FLASK_DEBUG", default=False)
    SQLALCHEMY_ECHO = _env_flag("SQLALCHEMY_ECHO", default=False)
    # Random per process when unset, never a literal: a value written in the repository would let anyone forge a
    # token against a development instance that is reachable from a network. The cost is that every process draws
    # its own, so a development server with several worker processes must set JWT_SECRET_KEY (and SECRET_KEY).
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or os.environ.get("SECRET_KEY") or secrets.token_hex(32)


class ProductionConfig(Config):
    """
    Production configuration.
    No fallback values for required secrets — all resolve to None if absent.
    Startup validation in app.py's create_app() checks for missing values and
    raises a RuntimeError listing every missing variable before the app binds
    to any port, ensuring fast and visible failure rather than silent misconfig.

    All values are injected by the deployment platform's own secret mechanism
    at container launch. The flow is:
        A secret store
            → Infrastructure-as-code reads and assembles it into a deployable secret
                → The orchestrator injects it as environment variables at launch
                    → App reads here via os.environ.get()
    """

    DEBUG = False
    SQLALCHEMY_ECHO = False

    # Swagger UI is off in production unless explicitly enabled. It advertises
    # every route and schema to anyone who can reach the API.
    ENABLE_SWAGGER = _env_flag("ENABLE_SWAGGER", default=False)

    # .get() with no fallback, not os.environ['KEY']: the latter raises a bare
    # KeyError at import time, before the logger is even configured, instead
    # of resolving to None and letting create_app()'s validation block name
    # every missing variable at once.
    SECRET_KEY = os.environ.get("SECRET_KEY")  # validated in app.py
    # No SECRET_KEY fallback: production requires a JWT key of its own, checked in app.py.
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY")

    # No SQLite fallback. None here causes SQLAlchemy to raise at startup
    # rather than silently connecting to a local file — validated in app.py.
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL")

    # No localhost fallbacks either: a deploy that forgot these would talk to an unauthenticated local Redis
    # (and, with the limiter failing open, quietly lose its rate limits). create_app names each missing one.
    REDIS_URL = os.environ.get("REDIS_URL") or None
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL") or None
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND") or None

    # The bucket must be named; there is no default (see resolve_s3_settings).
    STORAGE_S3_REGION, STORAGE_S3_BUCKET = resolve_s3_settings(os.environ, default_bucket=None)
    RATELIMIT_STORAGE_URI = _get_ratelimit_redis_url(default=None)


class TestingConfig(Config):
    """
    Testing configuration.
    Uses in-memory SQLite unless TEST_DATABASE_URL selects a disposable
    server database, so tests run without any external services.
    Redis is pointed at DB 15 to avoid polluting other databases if
    a local Redis happens to be running.
    """

    TESTING = True
    # The suite's fixtures and flows use short passwords such as "password123"; tests of the shipped default set
    # MIN_PASSWORD_LENGTH back to Config's value (tests/auth/test_password_minimum.py).
    MIN_PASSWORD_LENGTH = 8
    # Never DATABASE_URL: that names a real database in CI and deployed
    # environments, and the suite drops every table it creates.
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL") or "sqlite:///:memory:"
    REDIS_URL = "redis://localhost:6379/15"

    # The local storage backend's default root is a repo-relative directory
    # (./var/storage); tests instead write to a private directory made with
    # mkdtemp (mode 0700, a name nobody can guess or plant files in ahead of
    # time), so a run never leaves files behind in the working tree and another
    # user of the machine cannot pre-create the path.
    STORAGE_LOCAL_ROOT = _PrivateTempDirectory("nexusdeploy-test-storage-")

    # Fixed test-only keys. Without these the suite cannot run unless the caller
    # happens to export SECRET_KEY/JWT_SECRET_KEY — CI does, a developer running
    # `pytest` locally does not, and flask-jwt-extended then raises at init.
    # Values are deliberately obvious and carry no meaning outside tests.
    SECRET_KEY = os.environ.get("SECRET_KEY") or "testing-secret-key-not-used-anywhere-else"
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or "testing-jwt-secret-key-not-used-anywhere-else"

    # Rate limiting off in tests: limits are stateful across requests and would
    # make test order significant. The limiter's config is exercised separately.
    RATELIMIT_ENABLED = False


config = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
    "default": DevelopmentConfig,
}


def environment_name():
    """
    The deployment environment named by ENV. Unset or blank means production, in every
    entrypoint: a deploy that forgot ENV must not run development settings or seed
    default credentials. Local development sets ENV=development explicitly.
    """
    return (os.environ.get("ENV") or "").strip() or "production"
