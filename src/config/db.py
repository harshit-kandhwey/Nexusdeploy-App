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


SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")


def resolve_sslmode(environ, database_url):
    """
    TLS mode for the privileged connection init_db opens. DB_SSLMODE wins, then the ``sslmode`` query
    parameter of DATABASE_URL, then ``require`` (the value it always used). Returns (mode, error).
    For verify-ca and verify-full the CA file comes from libpq's own PGSSLROOTCERT.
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
    return raw, None
