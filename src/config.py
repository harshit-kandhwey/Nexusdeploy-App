import os
from datetime import timedelta
from urllib.parse import urlparse, urlunparse


def _env_flag(name, default=False):
    """Read a boolean from the environment. Empty/unset falls back to default."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _get_cors_origins():
    """
    Comma-separated allowlist of browser origins, e.g.
        CORS_ORIGINS=https://console.example.com,https://admin.example.com

    Default is an empty list — no cross-origin browser access. The monitoring
    console is served same-origin through the nginx reverse proxy, so it needs
    no CORS grant. A bare CORS() would send Access-Control-Allow-Origin: * on an
    authenticated API, which is what we are avoiding here.
    """
    raw = os.environ.get("CORS_ORIGINS", "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def parse_trusted_proxy_count(raw):
    """
    Number of reverse proxies in front of the app whose forwarded headers are
    trusted. Unset or empty means 0: forwarded headers are ignored, so a client
    cannot pick its own address. Anything but a non-negative integer raises
    ValueError, so a typo never silently widens (or drops) the trust.
    """
    if raw is None or raw.strip() == "":
        return 0
    try:
        count = int(raw.strip())
    except ValueError:
        raise ValueError(f"TRUSTED_PROXY_COUNT must be a non-negative integer, got {raw!r}") from None
    if count < 0:
        raise ValueError(f"TRUSTED_PROXY_COUNT must be a non-negative integer, got {raw!r}")
    return count


# Values that ship in .env.example, docker-compose.yml or the dev/test configs.
# A production secret containing any of these was copied, not generated.
_PLACEHOLDER_MARKERS = ("change-me", "changeme", "do-not-use", "not-used-anywhere", "your-secret", "example")
MIN_SECRET_LENGTH = 32


def secret_problems(name, value):
    """Reasons a production secret is unacceptable; empty when it is fine. Never echoes the value."""
    problems = []
    if any(marker in value.lower() for marker in _PLACEHOLDER_MARKERS):
        problems.append(f"{name} is a placeholder value; generate a random one (for example `openssl rand -hex 32`)")
    if len(value) < MIN_SECRET_LENGTH:
        problems.append(f"{name} is shorter than {MIN_SECRET_LENGTH} characters")
    return problems


# name -> (option, default, minimum). Sized per process: a gunicorn worker or a
# Celery child holds up to pool_size + max_overflow connections, so the database
# sees replicas x processes x (pool_size + max_overflow). Defaults are SQLAlchemy's
# own, except recycle and pre_ping, which keep a pool alive across idle-connection
# kills by a database, proxy or NAT.
_POOL_SETTINGS = {
    "DB_POOL_SIZE": ("pool_size", 5, 1),
    "DB_MAX_OVERFLOW": ("max_overflow", 10, 0),
    "DB_POOL_TIMEOUT": ("pool_timeout", 30, 1),
    "DB_POOL_RECYCLE": ("pool_recycle", 1800, -1),
}


def parse_engine_options(environ):
    """
    SQLAlchemy engine options from DB_POOL_SIZE, DB_MAX_OVERFLOW, DB_POOL_TIMEOUT,
    DB_POOL_RECYCLE (seconds, -1 disables) and DB_POOL_PRE_PING. Returns
    (options, errors); every invalid value is reported, none is silently defaulted.
    """
    options, errors = {}, []
    for var, (key, default, minimum) in _POOL_SETTINGS.items():
        raw = environ.get(var)
        if raw is None or raw.strip() == "":
            options[key] = default
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            errors.append(f"{var} must be an integer, got {raw!r}")
            continue
        if value < minimum:
            errors.append(f"{var} must be at least {minimum}, got {value}")
            continue
        options[key] = value
    pre_ping = (environ.get("DB_POOL_PRE_PING") or "").strip().lower()
    if pre_ping in ("", "1", "true", "yes", "on"):
        options["pool_pre_ping"] = True
    elif pre_ping in ("0", "false", "no", "off"):
        options["pool_pre_ping"] = False
    else:
        errors.append(f"DB_POOL_PRE_PING must be true or false, got {environ.get('DB_POOL_PRE_PING')!r}")
    return options, errors


# name -> (option, default, minimum). The soft limit raises inside the task so it can
# clean up; the hard limit kills the child. The visibility timeout is how long Redis
# waits for an acknowledgement before redelivering, so it must outlast the hard limit.
_CELERY_SETTINGS = {
    "CELERY_TASK_SOFT_TIME_LIMIT": ("task_soft_time_limit", 30, 1),
    "CELERY_TASK_TIME_LIMIT": ("task_time_limit", 60, 2),
    "CELERY_PREFETCH_MULTIPLIER": ("worker_prefetch_multiplier", 1, 1),
    "CELERY_VISIBILITY_TIMEOUT": ("visibility_timeout", 3600, 60),
}


def parse_celery_options(environ):
    """
    Celery reliability settings from CELERY_TASK_SOFT_TIME_LIMIT, CELERY_TASK_TIME_LIMIT
    (seconds), CELERY_PREFETCH_MULTIPLIER and CELERY_VISIBILITY_TIMEOUT (seconds).
    Returns (options, errors); every invalid value is reported, none silently defaulted.
    """
    options, errors = {}, []
    for var, (key, default, minimum) in _CELERY_SETTINGS.items():
        raw = environ.get(var)
        if raw is None or raw.strip() == "":
            options[key] = default
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            errors.append(f"{var} must be an integer, got {raw!r}")
            continue
        if value < minimum:
            errors.append(f"{var} must be at least {minimum}, got {value}")
            continue
        options[key] = value
    if not errors:
        if options["task_soft_time_limit"] >= options["task_time_limit"]:
            errors.append("CELERY_TASK_SOFT_TIME_LIMIT must be lower than CELERY_TASK_TIME_LIMIT")
        if options["visibility_timeout"] <= options["task_time_limit"]:
            errors.append(
                "CELERY_VISIBILITY_TIMEOUT must be higher than CELERY_TASK_TIME_LIMIT, "
                "or Redis redelivers a task that is still running"
            )
    return options, errors


# name -> (option, default, minimum, maximum). bcrypt's cost is exponential: each
# +1 doubles the time to hash (and to check) a password. 12 is bcrypt's own default.
_SECURITY_SETTINGS = {
    "MAX_CONTENT_LENGTH": ("MAX_CONTENT_LENGTH", 1024 * 1024, 1024, None),
    "BCRYPT_ROUNDS": ("BCRYPT_ROUNDS", 12, 4, 20),
    "JWT_ACCESS_TOKEN_EXPIRES_SECONDS": ("access_seconds", 3600, 60, None),
    "JWT_REFRESH_TOKEN_EXPIRES_SECONDS": ("refresh_seconds", 30 * 24 * 3600, 60, None),
    "REFRESH_REUSE_GRACE_SECONDS": ("refresh_reuse_grace", 10, 0, 300),
    "LOGIN_LOCKOUT_THRESHOLD": ("lockout_threshold", 5, 0, 100),
    "LOGIN_LOCKOUT_BASE_SECONDS": ("lockout_base", 60, 1, 3600),
    "LOGIN_LOCKOUT_MAX_SECONDS": ("lockout_max", 900, 1, 86400),
}
PRODUCTION_MIN_BCRYPT_ROUNDS = 10


def parse_security_options(environ, production=False, bcrypt_default=12, lockout_default=5):
    """
    Request-size limit, password-hashing cost and token lifetimes. Returns
    (options, errors); every invalid value is reported, none silently defaulted.
    In production the bcrypt cost has a floor, and a wildcard CORS origin is refused.
    """
    options, errors = {}, []
    for var, (key, default, minimum, maximum) in _SECURITY_SETTINGS.items():
        if var == "BCRYPT_ROUNDS":
            default = bcrypt_default
        if var == "LOGIN_LOCKOUT_THRESHOLD":
            default = lockout_default
        raw = environ.get(var)
        if raw is None or raw.strip() == "":
            options[key] = default
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            errors.append(f"{var} must be an integer, got {raw!r}")
            continue
        if value < minimum or (maximum is not None and value > maximum):
            bound = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
            errors.append(f"{var} must be {bound}, got {value}")
            continue
        options[key] = value
    if "access_seconds" in options and "refresh_seconds" in options:
        if options["refresh_seconds"] < options["access_seconds"]:
            errors.append("JWT_REFRESH_TOKEN_EXPIRES_SECONDS must not be shorter than JWT_ACCESS_TOKEN_EXPIRES_SECONDS")
    if "lockout_base" in options and "lockout_max" in options and options["lockout_max"] < options["lockout_base"]:
        errors.append("LOGIN_LOCKOUT_MAX_SECONDS must not be shorter than LOGIN_LOCKOUT_BASE_SECONDS")
    if production:
        rounds = options.get("BCRYPT_ROUNDS")
        if rounds is not None and rounds < PRODUCTION_MIN_BCRYPT_ROUNDS:
            errors.append(f"BCRYPT_ROUNDS must be at least {PRODUCTION_MIN_BCRYPT_ROUNDS} in production")
        if "*" in [o.strip() for o in environ.get("CORS_ORIGINS", "").split(",")]:
            errors.append("CORS_ORIGINS must list origins explicitly in production, not '*'")
    return options, errors


def parse_metrics_port(raw):
    """
    METRICS_PORT: an internal port on which the gunicorn master serves /metrics.
    None (unset or empty) keeps /metrics on the public port. Anything but an
    integer in 1024..65535 other than 5000 raises ValueError.
    """
    if raw is None or raw.strip() == "":
        return None
    try:
        port = int(raw.strip())
    except ValueError:
        raise ValueError(f"METRICS_PORT must be an integer, got {raw!r}") from None
    if not 1024 <= port <= 65535 or port == 5000:
        raise ValueError(f"METRICS_PORT must be between 1024 and 65535 and not 5000, got {port}")
    return port


def is_disposable_test_database(uri):
    """
    True only for a database the test suite may create and drop tables in:
    in-memory SQLite, or a server database whose name has a "test" token
    (nexusdeploy_test, test_db). Anything else — including a file-backed
    SQLite database such as the dev one — is refused.
    """
    if not uri:
        return False
    parsed = urlparse(uri)
    if parsed.scheme.startswith("sqlite"):
        return parsed.path in ("", "/", "/:memory:")
    name = parsed.path.lstrip("/")
    return "test" in name.replace("-", "_").split("_")


def redact_url(url):
    """
    Mask the password in a URL so it is safe to log.

    Redis/DB URLs carry credentials in the netloc; CloudWatch retains whatever
    we print, so never log one raw.
    """
    if not url:
        return repr(url)
    try:
        parsed = urlparse(url)
    except ValueError:
        return "<unparseable>"
    if parsed.password:
        netloc = parsed.netloc.replace(f":{parsed.password}@", ":***@", 1)
        parsed = parsed._replace(netloc=netloc)
    return urlunparse(parsed)


def _get_ratelimit_redis_url():
    ratelimit_redis_url = os.environ.get("RATELIMIT_REDIS_URL")
    if ratelimit_redis_url:
        return ratelimit_redis_url

    redis_url = os.environ.get("REDIS_URL")
    if redis_url:
        parsed = urlparse(redis_url)
        # A Redis URL's path IS the database index ("/0"), so isolating rate
        # limits on DB 1 means REPLACING that segment, not appending to it.
        # Appending turned "redis://host:6379/0" into "redis://host:6379/0/1",
        # a path of "/0/1" that is not a valid database selector.
        return urlunparse(
            (
                parsed.scheme,
                parsed.netloc,
                "/1",
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )

    return "redis://localhost:6379/1"


class Config:
    """Base configuration"""

    SECRET_KEY = os.environ.get("SECRET_KEY")

    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or "sqlite:///dev.db"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ECHO = False

    REDIS_URL = os.environ.get("REDIS_URL") or "redis://localhost:6379/0"

    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL") or "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND") or "redis://localhost:6379/0"

    # Per-slot queue name in blue-green environments (terraform sets this to
    # "tasks-<var.environment>", which already carries the slot suffix) —
    # "celery" is Celery's own built-in default, used everywhere this isn't
    # set (local dev, tests, dev environment). See
    # docs/design-decisions.md#per-slot-celery-queues-close-the-worker-version-skew-gap.
    CELERY_TASK_QUEUE = os.environ.get("CELERY_TASK_QUEUE") or "celery"

    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or os.environ.get("SECRET_KEY")
    # Pinned rather than left to the library default, so the accepted signing
    # algorithm is a stated decision: a token signed with any other one is rejected.
    JWT_ALGORITHM = "HS256"
    JWT_DECODE_ALGORITHMS = ["HS256"]
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=1)
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(days=30)

    AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
    S3_BUCKET = os.environ.get("S3_BUCKET", "nexusdeploy-attachments")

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

    # Minimum password length. The 72-byte ceiling is enforced in the API layer:
    # bcrypt silently truncates beyond 72 bytes, so a longer passphrase would
    # give a false sense of strength.
    MIN_PASSWORD_LENGTH = 8

    VERSION = os.environ.get("VERSION", "unknown")

    # Enabled per-config below; deployed dev must not run with DEBUG on.
    DEBUG = False
    TESTING = False


class DevelopmentConfig(Config):
    """
    Development configuration.
    Safe fallback values so the app starts without any environment setup.
    These values are intentionally obvious — they must never reach production.

    DEBUG and SQLALCHEMY_ECHO default on for local work but are env-gated,
    because the *deployed* dev environment also loads this config (ECS sets
    ENV=development there). SQLALCHEMY_ECHO logs every statement with its bind
    parameters — bcrypt hashes and emails — and on ECS those go to CloudWatch,
    so dev's task definition turns both off.
    """

    DEBUG = _env_flag("FLASK_DEBUG", default=True)
    SQLALCHEMY_ECHO = _env_flag("SQLALCHEMY_ECHO", default=True)
    SECRET_KEY = os.environ.get("SECRET_KEY") or "dev-secret-key-DO-NOT-USE-IN-PROD-32b"
    JWT_SECRET_KEY = (
        os.environ.get("JWT_SECRET_KEY") or os.environ.get("SECRET_KEY") or "dev-secret-key-DO-NOT-USE-IN-PROD-32b"
    )


class ProductionConfig(Config):
    """
    Production configuration.
    No fallback values for required secrets — all resolve to None if absent.
    Startup validation in app.py's create_app() checks for missing values and
    raises a RuntimeError listing every missing variable before the app binds
    to any port, ensuring fast and visible failure rather than silent misconfig.

    All values are injected by ECS from AWS Secrets Manager at container launch.
    The flow is:
        SSM Parameter Store
            → Terraform reads and assembles into Secrets Manager secret
                → ECS injects as environment variables at task launch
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


class TestingConfig(Config):
    """
    Testing configuration.
    Uses in-memory SQLite unless TEST_DATABASE_URL selects a disposable
    server database, so tests run without any external services.
    Redis is pointed at DB 15 to avoid polluting other databases if
    a local Redis happens to be running.
    """

    TESTING = True
    # Never DATABASE_URL: that names a real database in CI and deployed
    # environments, and the suite drops every table it creates.
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL") or "sqlite:///:memory:"
    REDIS_URL = "redis://localhost:6379/15"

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
