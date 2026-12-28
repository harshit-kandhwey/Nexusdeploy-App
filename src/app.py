import ipaddress
import os
import secrets
import time
from datetime import timedelta

from flask import Flask, current_app, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import (
    config,
    is_disposable_test_database,
    parse_celery_options,
    parse_engine_options,
    parse_env_settings,
    parse_jwt_signing_keys,
    parse_metrics_port,
    parse_security_options,
    parse_trusted_proxy_count,
    redact_url,
    resolve_app_sslmode,
    resolve_sslmode,
    secret_problems,
)
from .extensions import cors, db, init_celery, init_redis, jwt, limiter, migrate, swagger
from .runtime.logs import configure_logging, parse_log_settings
from .runtime.otel import instrument, setup_tracing
from .runtime.queue_metrics import QueueDepthCollector
from .runtime.request_id import init_request_id
from .services import sessions
from .services.idempotency import IdempotencyConflict, IdempotencyInProgress
from .utils.network import host_is_private, plain_http_allowed, plaintext_redis_to_public_host, scheme_of
from .utils.validation import ValidationError

# Defined at module level so they survive across requests; exposed at /metrics.
REQUEST_COUNT = Counter("app_requests_total", "Total HTTP requests", ["method", "endpoint", "status"])
REQUEST_LATENCY = Histogram("app_request_latency_seconds", "HTTP request latency in seconds", ["endpoint"])

# The method is a label, and a client chooses it (the server accepts any token of 3 to 20 letters): every other
# method is counted as OTHER, so the number of series stays fixed.
COUNTED_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")

MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "migrations")


# Unauthenticated and it queries the database and Redis, so /health is limited per client address and its answer
# is reused for HEALTH_CACHE_SECONDS: a flood of callers costs one check per window, not one each. The cache is
# per process (the answer is about this process's connections) and per app. A module-level view, registered with
# add_url_rule: flask-limiter keeps decorated limits by the view's name for the whole process, so a view defined
# inside create_app would stack one more copy of the limit for every app built.
# Loopback callers are exempt: the container check runs on the task itself, and on a shared limiter store every
# co-located task would share the one key 127.0.0.1 and be reported unhealthy. Loopback only, not private ranges.
# remote_addr is the socket peer, or the client taken from X-Forwarded-For when TRUSTED_PROXY_COUNT is set (ProxyFix):
# a TRUSTED_PROXY_COUNT larger than the real proxy chain lets a client claim 127.0.0.1 and skip the limit, which
# the cache above still bounds.
def _health_caller_is_loopback():
    try:
        return ipaddress.ip_address(request.remote_addr).is_loopback
    except ValueError:  # None or garbage
        return False


@limiter.limit(lambda: current_app.config["HEALTH_RATE_LIMIT"], exempt_when=_health_caller_is_loopback)
def health():
    app = current_app
    ttl = app.config["HEALTH_CACHE_SECONDS"]
    cached = app.extensions.get("health_cache")
    now = time.monotonic()
    if ttl > 0 and cached and now - cached[0] < ttl:
        return cached[1], cached[2]
    body, status = _check_health()
    # Only the body is kept: a Response object is single-use.
    app.extensions["health_cache"] = (now, body.get_json(), status)
    return body, status


def _check_health():
    app = current_app
    from .extensions import redis_client

    # Database check
    try:
        db.session.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception as e:
        app.logger.error(f"Database health check failed: {e}")
        return (
            jsonify(
                {
                    "status": "unhealthy",
                    "database": "unhealthy",
                    "redis": "unknown",
                }
            ),
            503,
        )

    # Redis check
    try:
        redis_client.ping()
        redis_status = "healthy"
    except Exception as e:
        app.logger.error(f"Redis health check failed: {e}")
        redis_status = "unhealthy"

    overall = "healthy" if redis_status == "healthy" else "unhealthy"
    return jsonify(
        {
            "status": overall,
            "database": db_status,
            "redis": redis_status,
        }
    ), (200 if overall == "healthy" else 503)


def create_app(config_name):
    """Application factory"""
    if config_name not in config:
        raise RuntimeError(f"Unknown ENV {config_name!r}: expected one of {', '.join(sorted(config))}")
    app = Flask(__name__)
    app.config.from_object(config[config_name])
    app.config["ENV"] = "development" if config_name == "default" else config_name

    # Flask's app.logger inherits root's level (WARNING by default), so any
    # INFO diagnostic emitted before this call is dropped — including the
    # rate-limiter storage line below. basicConfig must precede it.
    init_request_id(app)
    log_level, log_format, log_errors = parse_log_settings(os.environ)
    if log_errors:
        raise RuntimeError("Invalid logging settings:\n" + "\n".join(f"  - {e}" for e in log_errors))
    app.config["LOG_LEVEL"], app.config["LOG_FORMAT"] = log_level, log_format
    configure_logging(log_level, log_format)

    if config_name == "testing" and (os.environ.get("ENV") or "").strip() == "production":
        raise RuntimeError("Refusing to run the testing config when ENV=production: it creates and drops tables.")
    if config_name == "testing" and not is_disposable_test_database(app.config["SQLALCHEMY_DATABASE_URI"]):
        raise RuntimeError(
            "Refusing to run the testing config against a database that is not disposable: "
            f"{redact_url(app.config['SQLALCHEMY_DATABASE_URI'])}. TEST_DATABASE_URL must be in-memory SQLite "
            "or a local server database (localhost, a loopback address or a bare service name) whose name "
            "starts or ends with 'test' (e.g. nexusdeploy_test)."
        )

    # The TLS mode production validated for the app's own PostgreSQL connection; handed to the engine below.
    app_sslmode = None

    # Collects every problem before raising, so a fresh deploy reports all
    # of them at once instead of one restart-fix-restart cycle per variable.
    if config_name == "production":
        problems = []

        secret_key = app.config.get("SECRET_KEY")
        jwt_secret_key = app.config.get("JWT_SECRET_KEY")

        if not secret_key:
            problems.append("SECRET_KEY")
        else:
            problems.extend(secret_problems("SECRET_KEY", secret_key))

        if not jwt_secret_key:
            problems.append("JWT_SECRET_KEY")
        else:
            problems.extend(secret_problems("JWT_SECRET_KEY", jwt_secret_key))
            if jwt_secret_key == secret_key:
                problems.append("JWT_SECRET_KEY must differ from SECRET_KEY")

        if not app.config.get("SQLALCHEMY_DATABASE_URI"):
            problems.append(
                "SQLALCHEMY_DATABASE_URI (set via DATABASE_URL env var) — "
                "without this the app has no database. "
                "Check that the orchestrator's secret injection is configured correctly."
            )

        # No localhost fallback for Redis: a missing address would otherwise reach an unauthenticated local one.
        for var in ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
            if not app.config.get(var):
                problems.append(var)

        # redis:// is clear text: the JWT blocklist, lockout counters and Celery messages would cross the network
        # unencrypted. A private address or service name is allowed; anything else needs rediss://.
        for var, url in (
            ("REDIS_URL", app.config.get("REDIS_URL")),
            ("CELERY_BROKER_URL", app.config.get("CELERY_BROKER_URL")),
            ("CELERY_RESULT_BACKEND", app.config.get("CELERY_RESULT_BACKEND")),
            ("RATELIMIT_REDIS_URL", app.config.get("RATELIMIT_STORAGE_URI")),
        ):
            if plaintext_redis_to_public_host(url):
                problems.append(
                    f"{var} uses redis:// to a host that is not private: use rediss:// (TLS), or a private address"
                )

        # The privileged init_db connection reads DB_SSLMODE; the app's own connection reads DATABASE_URL.
        # Neither may turn TLS off.
        _mode, sslmode_error = resolve_sslmode(os.environ, None, production=True)
        if sslmode_error:
            problems.append(sslmode_error)
        _mode, url_error = resolve_sslmode({}, app.config.get("SQLALCHEMY_DATABASE_URI"), production=True)
        if url_error:
            problems.append(url_error)
        # Not disabled is not enough: with no sslmode, or ``prefer``, libpq falls back to a clear connection when
        # TLS is refused or stripped. The engine is given the mode below, so it enforces what was checked here.
        database_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
        if database_uri.startswith("postgres") and not (sslmode_error or url_error):
            app_sslmode, app_ssl_errors = resolve_app_sslmode(os.environ, database_uri)
            problems.extend(app_ssl_errors)

        if problems:
            for var in problems:
                app.logger.critical("STARTUP FAILED: %s", var)
            raise RuntimeError(
                "Production startup failed. Fix these environment variables:\n"
                + "\n".join(f"  - {v}" for v in problems)
            )

    # Forwarded headers are trusted only for as many hops as the deployment
    # declares; with none, X-Forwarded-For is ignored and remote_addr stays the
    # peer, so rate limits and audit rows cannot be steered by a client.
    try:
        proxy_count = parse_trusted_proxy_count(os.environ.get("TRUSTED_PROXY_COUNT"))
    except ValueError as exc:
        app.logger.critical("STARTUP FAILED: %s", exc)
        raise RuntimeError(f"Startup failed: {exc}") from exc
    app.config["TRUSTED_PROXY_COUNT"] = proxy_count

    celery_options, celery_errors = parse_celery_options(os.environ)
    if celery_errors:
        for error in celery_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in celery_errors))
    app.config["CELERY_OPTIONS"] = celery_options

    # JWT signing-key rotation: retired keys still verify an already-issued token, never sign
    # a new one. See config/auth.py's parse_jwt_signing_keys for the rotation procedure.
    retired_keys, jwt_key_errors = parse_jwt_signing_keys(
        os.environ,
        app.config["JWT_SECRET_KEY_ID"],
        app.config["JWT_SECRET_KEY"],
        production=config_name == "production",
    )
    if jwt_key_errors:
        for error in jwt_key_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in jwt_key_errors))
    app.config["JWT_SIGNING_KEYS"] = {app.config["JWT_SECRET_KEY_ID"]: app.config["JWT_SECRET_KEY"], **retired_keys}

    security, security_errors = parse_security_options(
        os.environ,
        production=config_name == "production",
        # Testing hashes at bcrypt's minimum cost: the suite creates hundreds of users.
        bcrypt_default=4 if config_name == "testing" else 12,
        # Off in tests unless a test turns it on: the counters live in Redis and would carry over.
        lockout_default=0 if config_name == "testing" else 5,
    )
    if security_errors:
        for error in security_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in security_errors))
    app.config["MAX_CONTENT_LENGTH"] = security["MAX_CONTENT_LENGTH"]
    app.config["BCRYPT_ROUNDS"] = security["BCRYPT_ROUNDS"]
    app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(seconds=security["access_seconds"])
    app.config["JWT_REFRESH_TOKEN_EXPIRES"] = timedelta(seconds=security["refresh_seconds"])
    app.config["REFRESH_REUSE_GRACE_SECONDS"] = security["refresh_reuse_grace"]
    app.config["LOGIN_LOCKOUT_THRESHOLD"] = security["lockout_threshold"]
    # A threshold of 0 turns lockout off, the name-wide lock included.
    name_threshold = security["lockout_name_threshold"] if security["lockout_threshold"] else 0
    app.config["LOGIN_LOCKOUT_NAME_THRESHOLD"] = name_threshold
    app.config["LOGIN_LOCKOUT_BASE_SECONDS"] = security["lockout_base"]
    app.config["LOGIN_LOCKOUT_MAX_SECONDS"] = security["lockout_max"]

    try:
        app.config["METRICS_PORT"] = parse_metrics_port(os.environ.get("METRICS_PORT"))
    except ValueError as exc:
        app.logger.critical("STARTUP FAILED: %s", exc)
        raise RuntimeError(f"Startup failed: {exc}") from exc

    # Integer and enumerated settings: only those set in the environment replace the Config defaults.
    env_settings, env_errors = parse_env_settings(os.environ)
    if env_errors:
        for error in env_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in env_errors))
    app.config.update(env_settings)

    # Adapter selectors: fail fast on a typo rather than at first upload/send.
    adapter_errors = []
    if app.config["STORAGE_BACKEND"] not in ("local", "s3"):
        adapter_errors.append(f"STORAGE_BACKEND must be 'local' or 's3', got {app.config['STORAGE_BACKEND']!r}")
    if app.config["EMAIL_BACKEND"] not in ("console", "smtp"):
        adapter_errors.append(f"EMAIL_BACKEND must be 'console' or 'smtp', got {app.config['EMAIL_BACKEND']!r}")
    if app.config["SCAN_BACKEND"] not in ("none", "clamav"):
        adapter_errors.append(f"SCAN_BACKEND must be 'none' or 'clamav', got {app.config['SCAN_BACKEND']!r}")
    # The console backend logs email content, and production must not log tokens.
    if config_name == "production":
        if app.config["EMAIL_BACKEND"] == "console":
            adapter_errors.append("EMAIL_BACKEND=console is not allowed in production: it logs email content; use smtp")
        if app.config["CONSOLE_EMAIL_SHOW_BODY"]:
            adapter_errors.append("CONSOLE_EMAIL_SHOW_BODY is not allowed in production")
        # A default bucket name is a guess anyone can make; the operator must name theirs.
        if app.config["STORAGE_BACKEND"] == "s3" and not app.config.get("STORAGE_S3_BUCKET"):
            adapter_errors.append("STORAGE_S3_BUCKET is required in production when STORAGE_BACKEND=s3")
        # Without a scanner every upload is marked clean and served to the team.
        if app.config["SCAN_BACKEND"] != "clamav":
            adapter_errors.append("SCAN_BACKEND=none is not allowed in production: uploads would be served unscanned")
        # A token in a query string is kept in browser history and proxy logs; a fragment is not sent to servers.
        for setting in ("PASSWORD_RESET_URL", "EMAIL_VERIFICATION_URL", "REGISTRATION_URL"):
            template = app.config.get(setting) or ""
            if not template:
                continue
            if "{token}" in template:
                before_fragment, has_fragment, _ = template.partition("#")
                if not has_fragment or "{token}" in before_fragment:
                    adapter_errors.append(
                        f"{setting} must put {{token}} in the URL fragment (after #), not the path or query string"
                    )
            # The link carries a credential: https, or plain http only to a private or loopback host.
            if scheme_of(template) != "https" and not (scheme_of(template) == "http" and plain_http_allowed(template)):
                adapter_errors.append(f"{setting} must be an https URL (http only to a private or loopback host)")
        # An unsigned webhook can be forged by anyone who learns the URL.
        if app.config.get("WEBHOOK_URL") and not app.config.get("WEBHOOK_SECRET"):
            adapter_errors.append("WEBHOOK_SECRET is required in production when WEBHOOK_URL is set")
        webhook_url = app.config.get("WEBHOOK_URL") or ""
        if webhook_url and scheme_of(webhook_url) != "https" and not plain_http_allowed(webhook_url):
            adapter_errors.append("WEBHOOK_URL must be https, or http to a private or loopback host")
        # /metrics on the public port exposes queue names and endpoint counts to anyone who can reach it.
        if not app.config["METRICS_PORT"]:
            adapter_errors.append("METRICS_PORT is required in production: /metrics must not be on the public port")
        # The port is unauthenticated: an unset address would mean every interface, so it must be chosen.
        elif not (os.environ.get("METRICS_BIND") or "").strip():
            adapter_errors.append(
                "METRICS_BIND is required in production when METRICS_PORT is set: "
                "name the address the internal metrics port listens on (the pod or task address, or 127.0.0.1)"
            )
        # clamd has no TLS and no authentication: the files it scans would cross the network in clear.
        if app.config["SCAN_BACKEND"] == "clamav" and not host_is_private(app.config.get("CLAMAV_HOST")):
            adapter_errors.append(
                "CLAMAV_HOST must be a private address or service name in production: clamd has no TLS or "
                "authentication"
            )
    if config_name == "production" and app.config["EMAIL_BACKEND"] == "smtp" and not app.config["SMTP_USE_TLS"]:
        # The SMTP login would send the password in clear without TLS.
        if app.config["SMTP_USER"]:
            adapter_errors.append("SMTP_USER is set but SMTP_USE_TLS is off: the password would be sent in clear")
        # Without a login the mail itself (reset and registration links) would still cross a public network in clear.
        elif not host_is_private(app.config.get("SMTP_HOST")):
            adapter_errors.append(
                "SMTP_USE_TLS is off and SMTP_HOST is not a private host: reset and registration links would "
                "cross the network in clear"
            )
    if adapter_errors:
        for error in adapter_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in adapter_errors))

    # Rate limits: per-IP defaults for anonymous requests, a per-user budget for authenticated ones.
    from limits import parse_many

    limit_errors = []
    for var, default in (
        ("RATELIMIT_DEFAULT", "200 per day;50 per hour"),
        ("RATELIMIT_PER_USER", "1000 per hour"),
        ("HEALTH_RATE_LIMIT", "60 per minute"),
        ("BURNDOWN_LIVE_RATE_LIMIT", "20 per hour"),
    ):
        value = (os.environ.get(var) or "").strip() or default
        try:
            parse_many(value)
        except Exception:
            limit_errors.append(
                f"{var} is not a valid rate limit, got {value!r} (for example '100 per hour;1000 per day')"
            )
        app.config[var] = value
    if limit_errors:
        for error in limit_errors:
            app.logger.critical("STARTUP FAILED: %s", error)
        raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in limit_errors))

    # Pool options do not apply to SQLite (in-memory uses one shared connection).
    if not str(app.config.get("SQLALCHEMY_DATABASE_URI") or "").startswith("sqlite"):
        engine_options, pool_errors = parse_engine_options(os.environ)
        if pool_errors:
            for error in pool_errors:
                app.logger.critical("STARTUP FAILED: %s", error)
            raise RuntimeError("Startup failed:\n" + "\n".join(f"  - {e}" for e in pool_errors))
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {**engine_options, **app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {})}
        if app_sslmode:
            # The driver is told the mode, so the connection cannot fall back to libpq's default (prefer).
            connect_args = {**app.config["SQLALCHEMY_ENGINE_OPTIONS"].get("connect_args", {}), "sslmode": app_sslmode}
            app.config["SQLALCHEMY_ENGINE_OPTIONS"]["connect_args"] = connect_args

    # Before db.init_app(): SQLAlchemy instrumentation patches engine
    # creation itself, so it must run before Flask-SQLAlchemy creates one.
    setup_tracing()
    instrument(app)

    if proxy_count:
        # Outermost wrapper, so tracing and everything below see the real client.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count, x_host=proxy_count)

    db.init_app(app)

    # Make the throwaway hash used for unknown logins now, so the first such login
    # does not take twice as long as the rest.
    from .models.user import User

    with app.app_context():
        User.dummy_hash()
    # Absolute: gunicorn runs with --chdir src, where a relative "migrations" does not exist.
    migrate.init_app(app, db, directory=MIGRATIONS_DIR)
    jwt.init_app(app)
    limiter.init_app(app)

    # See Ephemeral-Deploy's docs/design-decisions.md#rate-limiter-storage-diagnostic-is-instrumentation-for-an-open-bug
    try:
        storage_backend = type(limiter.storage).__name__
    except Exception:
        storage_backend = "unset"

    app.logger.info(
        "Rate limiter storage: uri=%s backend=%s",
        redact_url(app.config.get("RATELIMIT_STORAGE_URI")),
        storage_backend,
    )

    # CORS is scoped to the configured origin allowlist (empty by default).
    # The monitoring console is same-origin via the nginx reverse proxy, so it
    # needs no grant; a bare CORS() would send Allow-Origin: * on an authed API.
    # ETag is exposed so a listed origin can read it and send it back in If-Match.
    cors.init_app(app, resources={r"/api/*": {"origins": app.config["CORS_ORIGINS"], "expose_headers": ["ETag"]}})

    init_redis(app)
    init_celery(app)

    @jwt.additional_headers_loader
    def add_kid_header(identity):
        # Every token this instance signs carries which key signed it, so a rotation can
        # retire an old key without invalidating every session created before the rotation.
        return {"kid": app.config["JWT_SECRET_KEY_ID"]}

    @jwt.encode_key_loader
    def encode_key(identity):
        # Always the current key: only decode_key_loader below ever considers a retired one.
        return app.config["JWT_SECRET_KEY"]

    # Random per process and never logged, so a forged token signed with a guessed or
    # source-readable value can never verify. It must not be empty: PyJWT treats an empty
    # HMAC key as a caller error (InvalidKeyError, an unhandled 500) rather than a signature
    # mismatch (InvalidSignatureError, which flask-jwt-extended turns into the normal 401/422).
    unknown_kid_key = secrets.token_hex(64)

    @jwt.decode_key_loader
    def decode_key(jwt_header, jwt_payload):
        # The header is unverified at this point (that is the whole reason a key must be
        # chosen before verification can happen) — an unrecognised or missing kid falls back to
        # a random per-process value that matches no real signature, so verification fails
        # exactly as it would for a token signed with a wrong key.
        kid = jwt_header.get("kid", app.config["JWT_SECRET_KEY_ID"])
        return app.config["JWT_SIGNING_KEYS"].get(kid) or unknown_kid_key

    @jwt.token_in_blocklist_loader
    def check_if_token_revoked(jwt_header, jwt_payload):
        from .extensions import redis_client as rc
        from .models.user import User

        if rc is None:
            app.logger.error("Redis unavailable; rejecting JWT because blocklist cannot be checked")
            return True
        try:
            if rc.exists(f"jti_blocklist:{jwt_payload['jti']}"):
                return True

            # A family is revoked when one of its refresh tokens was replayed, or on logout.
            if sessions.is_family_revoked(jwt_payload.get("fid")):
                return True

            # A token minted before the user's token_version was last bumped
            # (deactivation) is revoked. Tokens predating the "tv" claim count
            # as version 0, so they survive a rolling deploy. The same
            # identity-map lookup is reused by get_current_user_or_401.
            user = db.session.get(User, int(jwt_payload["sub"]))
            # A user that no longer exists has no valid token: revoked, not "nothing to compare".
            return user is None or jwt_payload.get("tv", 0) != user.token_version
        except Exception:
            app.logger.exception("Failed to check JWT blocklist")
            return True

    @jwt.revoked_token_loader
    def revoked_token(jwt_header, jwt_payload):
        # "msg" matches flask-jwt-extended's default, so an existing client reading that key
        # sees no difference; "error" is added (G7) so every error response from this API,
        # JWT-specific or not, carries the same uniform key. A refresh token that was already
        # consumed is the signal of a replay: see services/sessions.py.
        if jwt_payload.get("type") == "refresh":
            try:
                reuse = sessions.handle_reuse(jwt_payload, app.config["REFRESH_REUSE_GRACE_SECONDS"])
            except Exception:
                app.logger.exception("Failed to check for refresh-token reuse")
                reuse = None
            if reuse and reuse[1]:
                sessions.record_reuse(int(jwt_payload["sub"]))
        return jsonify({"msg": "Token has been revoked", "error": "Token has been revoked"}), 401

    @jwt.unauthorized_loader
    def missing_token(error_string):
        # Same status and "msg" as flask-jwt-extended's default (no JWT supplied); "error" is
        # added (G7) for envelope uniformity, same reasoning as revoked_token above.
        return jsonify({"msg": error_string, "error": error_string}), 401

    @jwt.invalid_token_loader
    def invalid_token(error_string):
        # Same status (422) and "msg" as the default (a malformed or unverifiable token).
        return jsonify({"msg": error_string, "error": error_string}), 422

    @jwt.expired_token_loader
    def expired_token(jwt_header, jwt_payload):
        # Same status and "msg" as the default (a syntactically valid but expired token).
        return jsonify({"msg": "Token has expired", "error": "Token has expired"}), 401

    # Off in production by default — /apidocs advertises every route and schema.
    # Set ENABLE_SWAGGER=true to expose it deliberately (e.g. a staging demo).
    if app.config["ENABLE_SWAGGER"]:
        app.config["SWAGGER"] = {
            "title": "NexusDeploy Project Management API",
            "version": app.config["VERSION"],
            "description": "Production-grade project management API",
            "termsOfService": "",
            "hide_top_bar": False,
            "securityDefinitions": {
                "Bearer": {
                    "type": "apiKey",
                    "name": "Authorization",
                    "in": "header",
                    "description": 'JWT Authorization header. Example: "Bearer {token}"',
                },
                "ApiKeyAuth": {
                    "type": "apiKey",
                    "name": "X-Api-Key",
                    "in": "header",
                    "description": "API key, accepted only by the routes that list it (POST /api-keys creates one).",
                },
            },
            "security": [{"Bearer": []}],
        }
        swagger.init_app(app)

    from .api.v1 import api_v1

    app.register_blueprint(api_v1, url_prefix="/api/v1")

    @app.before_request
    def before_request():
        from flask import request

        request.start_time = time.time()

    @app.after_request
    def after_request(response):
        from flask import request

        if hasattr(request, "start_time"):
            latency = time.time() - request.start_time
            REQUEST_LATENCY.labels(endpoint=request.endpoint or "unknown").observe(latency)
            REQUEST_COUNT.labels(
                method=request.method if request.method in COUNTED_METHODS else "OTHER",
                endpoint=request.endpoint or "unknown",
                status=response.status_code,
            ).inc()
        # No response is to be second-guessed by a browser's content sniffing.
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # Everything under the API (tokens, profiles, task data, the errors that go with them) is for one caller:
        # no browser or shared cache keeps it. The operational routes and /apidocs keep their own caching.
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # See Ephemeral-Deploy's docs/design-decisions.md#health-vs-ready
    app.add_url_rule("/health", "health", health)

    # Process-only liveness: no dependency is touched, so a database or Redis
    # outage never gets a healthy pod restarted.
    @app.route("/live")
    @limiter.exempt
    def live():
        return jsonify({"alive": True}), 200

    # Readiness: database, Redis and migrations at head. Failing it takes the
    # instance out of rotation without restarting it.
    @app.route("/ready")
    @limiter.exempt
    def ready():
        from .extensions import redis_client
        from .runtime.readiness import check_ready

        # Unauthenticated and exempt from the limiter, and each check runs two statements and a Redis ping: the
        # answer is reused per process for READY_CACHE_SECONDS, a failing one too (as /health does).
        ttl = app.config["READY_CACHE_SECONDS"]
        cached = app.extensions.get("ready_cache")
        now = time.monotonic()
        if ttl > 0 and cached and now - cached[0] < ttl:
            return jsonify(cached[1]), cached[2]
        is_ready, details = check_ready(redis_client)
        body = {"ready": is_ready, **details}
        status = 200 if is_ready else 503
        app.extensions["ready_cache"] = (now, body, status)
        return jsonify(body), status

    # A separate registry, not the process-wide one: the queue gauges are read from Redis at scrape time, so they
    # must not be written into (or duplicated by) the multiprocess metric files.
    queue_registry = CollectorRegistry()
    queue_registry.register(QueueDepthCollector(app.config["CELERY_BROKER_URL"], app.config["CELERY_TASK_QUEUE"]))

    @app.route("/metrics")
    @limiter.exempt
    def metrics():
        if app.config["METRICS_PORT"]:
            # Served on the internal port by the gunicorn master; not on the public one.
            return jsonify({"error": "Not found"}), 404
        if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
            registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(registry)
            body = generate_latest(registry)
        else:
            body = generate_latest()
        return body + generate_latest(queue_registry), 200, {"Content-Type": CONTENT_TYPE_LATEST}

    @app.route("/")
    def home():
        return (
            jsonify(
                {
                    "message": "NexusDeploy Project Management API",
                    "documentation": "/apidocs",
                }
            ),
            200,
        )

    @app.errorhandler(ValidationError)
    def invalid_request(error):
        body = {"error": error.message}
        if error.errors:
            body["errors"] = error.errors
        return jsonify(body), 400

    @app.errorhandler(IdempotencyConflict)
    def idempotency_conflict(error):
        return jsonify({"error": "Idempotency-Key was already used with a different request body"}), 409

    @app.errorhandler(IdempotencyInProgress)
    def idempotency_in_progress(error):
        return jsonify({"error": "request in progress"}), 409

    @app.errorhandler(413)
    def payload_too_large(error):
        return jsonify({"error": "Request body too large", "max_bytes": app.config["MAX_CONTENT_LENGTH"]}), 413

    @app.errorhandler(404)
    def not_found(error):
        return jsonify({"error": "Not found"}), 404

    @app.errorhandler(405)
    def method_not_allowed(error):
        # Routing answers 405 before any view runs; without this the body is Flask's HTML page. RFC 9110 requires
        # the Allow header on a 405, and the default response is the only thing that sets it.
        allow = {"Allow": ", ".join(sorted(error.valid_methods))} if getattr(error, "valid_methods", None) else {}
        return jsonify({"error": "Method not allowed"}), 405, allow

    @app.errorhandler(500)
    def internal_error(error):
        app.logger.error(f"Internal error: {error}")
        db.session.rollback()
        return jsonify({"error": "Internal server error"}), 500

    @app.errorhandler(OperationalError)
    def database_operational_error(error):
        # PostgreSQL aborted this transaction to resolve a deadlock (40P01) or a serialization failure (40001):
        # nothing was written, and the same request will normally succeed now. Any other database error is a 500.
        if getattr(error.orig, "pgcode", None) in ("40P01", "40001"):
            db.session.rollback()
            return (
                jsonify({"error": "The change conflicted with a concurrent one; retry the request"}),
                409,
                {"Retry-After": "1"},
            )
        return internal_error(error)

    return app
