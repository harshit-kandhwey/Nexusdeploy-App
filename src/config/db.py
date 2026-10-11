import ipaddress
from urllib.parse import parse_qs, urlparse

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


def _is_local_host(host):
    """
    A host that cannot be somebody's real database server: no host (a local socket), localhost, a loopback
    address, host.docker.internal, or a bare service name with no dot (a compose or CI service container).
    A private address or a fully qualified name can be a production server, so it does not qualify.
    """
    if not host or host in ("localhost", "host.docker.internal"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return "." not in host


def is_disposable_test_database(uri):
    """
    True only for a database the test suite may create and drop tables in: in-memory SQLite, or a server
    database that is local (see _is_local_host) and whose name starts or ends with a "test" token
    (nexusdeploy_test, test_db). A name such as prod_test on a real host, or prod_test_data anywhere, is
    refused, as is a file-backed SQLite database such as the dev one.
    """
    if not uri:
        return False
    parsed = urlparse(uri)
    if parsed.scheme.startswith("sqlite"):
        return parsed.path in ("", "/", "/:memory:")
    tokens = parsed.path.lstrip("/").replace("-", "_").split("_")
    if "test" not in (tokens[0], tokens[-1]):
        return False
    return _is_local_host(parsed.hostname)


SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")


def resolve_sslmode(environ, database_url, production=False):
    """
    TLS mode for the privileged connection init_db opens. DB_SSLMODE wins, then the ``sslmode`` query
    parameter of DATABASE_URL, then ``require`` (the value it always used). Returns (mode, error).
    For verify-ca and verify-full the CA file comes from libpq's own PGSSLROOTCERT. In production
    ``disable`` and ``allow`` are errors: they let the connection, and the password on it, go in clear.
    """
    raw = (environ.get("DB_SSLMODE") or "").strip().lower()
    source = "DB_SSLMODE"
    if not raw and database_url:
        from_url = parse_qs(urlparse(database_url).query).get("sslmode")
        raw, source = (from_url[0].strip().lower() if from_url else ""), "the sslmode parameter of DATABASE_URL"
    if not raw:
        return "require", None
    if raw not in SSL_MODES:
        return None, f"{source} must be one of {', '.join(SSL_MODES)}, got {raw!r}"
    if production and raw in ("disable", "allow"):
        return None, f"{source} must not be disable or allow in production"
    return raw, None


# The modes that make the engine itself refuse a clear connection. ``prefer`` falls back to clear text when TLS is
# refused or stripped, so it is not a transport guarantee.
ENFORCED_SSL_MODES = ("require", "verify-ca", "verify-full")


def resolve_app_sslmode(environ, database_url):
    """
    Production only, for a PostgreSQL URL: the TLS mode the application's own connection must use, and every
    reason it has none. The ``sslmode`` parameter of DATABASE_URL wins, then DB_SSLMODE; with neither there is no
    guarantee (libpq would pick ``prefer``), so that is an error. Every value that is given must be enforcing.
    Returns (mode, errors). Run after resolve_sslmode, which already names a ``disable`` or ``allow`` value.
    """
    sources = []
    from_url = parse_qs(urlparse(database_url or "").query).get("sslmode")
    if from_url:
        sources.append(("the sslmode parameter of DATABASE_URL", from_url[0].strip().lower()))
    from_env = (environ.get("DB_SSLMODE") or "").strip().lower()
    if from_env:
        sources.append(("DB_SSLMODE", from_env))
    if not sources:
        return None, [
            "the sslmode parameter of DATABASE_URL is required in production "
            f"(sslmode=require or stronger; or set DB_SSLMODE to one of {', '.join(ENFORCED_SSL_MODES)})"
        ]
    allowed = f"{', '.join(ENFORCED_SSL_MODES[:-1])} or {ENFORCED_SSL_MODES[-1]}"
    errors = [
        f"{source} must be {allowed} in production, got {raw!r}"
        for source, raw in sources
        if raw not in ENFORCED_SSL_MODES
    ]
    return (None if errors else sources[0][1]), errors
