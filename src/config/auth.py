# Values that ship in .env.example, docker-compose.yml or the dev/test configs.
# A production secret containing any of these was copied, not generated.
_PLACEHOLDER_MARKERS = ("change-me", "changeme", "do-not-use", "not-used-anywhere", "your-secret", "example")
MIN_SECRET_LENGTH = 32
MIN_DISTINCT_CHARACTERS = 12


def _repeats(value):
    """True when the value is a block of at most half its length repeated, with or without a partial last copy."""
    return any(value[period:] == value[:-period] for period in range(1, len(value) // 2 + 1))


def secret_problems(name, value):
    """Reasons a production secret is unacceptable; empty when it is fine. Never echoes the value."""
    problems = []
    if any(marker in value.lower() for marker in _PLACEHOLDER_MARKERS):
        problems.append(f"{name} is a placeholder value; generate a random one (for example `openssl rand -hex 32`)")
    if len(value) < MIN_SECRET_LENGTH:
        problems.append(f"{name} is shorter than {MIN_SECRET_LENGTH} characters")
    # Length alone passes "a" * 32 and "abcdefghijklmnopqrstuvwxyzabcdef". A generated key (openssl rand -hex 32
    # has 16 symbols) shows many distinct characters and no repeating block.
    if len(set(value)) < MIN_DISTINCT_CHARACTERS or _repeats(value):
        problems.append(
            f"{name} is too predictable: it needs at least {MIN_DISTINCT_CHARACTERS} distinct characters "
            "and must not be a shorter block repeated (generate one, for example `openssl rand -hex 32`)"
        )
    return problems


# name -> (option, default, minimum, maximum). bcrypt's cost is exponential: each
# +1 doubles the time to hash (and to check) a password. 12 is bcrypt's own default.
_SECURITY_SETTINGS = {
    "MAX_CONTENT_LENGTH": ("MAX_CONTENT_LENGTH", 1024 * 1024, 1024, None),
    "BCRYPT_ROUNDS": ("BCRYPT_ROUNDS", 12, 4, 20),
    "JWT_ACCESS_TOKEN_EXPIRES_SECONDS": ("access_seconds", 3600, 60, None),
    "JWT_REFRESH_TOKEN_EXPIRES_SECONDS": ("refresh_seconds", 30 * 24 * 3600, 60, None),
    "REFRESH_REUSE_GRACE_SECONDS": ("refresh_reuse_grace", 10, 0, 300),
    "LOGIN_LOCKOUT_THRESHOLD": ("lockout_threshold", 5, 0, 100),
    "LOGIN_LOCKOUT_NAME_THRESHOLD": ("lockout_name_threshold", 25, 0, 1000),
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


def parse_jwt_signing_keys(environ, current_kid, current_secret, production=False):
    """
    Retired JWT signing keys for rotation: JWT_RETIRED_SIGNING_KEYS is a comma-separated list
    of kid=secret pairs, still accepted to *verify* an already-issued token during a rotation
    window, never used to sign a new one. Rotate by: (1) deploy with the old key moved from
    JWT_SECRET_KEY into JWT_RETIRED_SIGNING_KEYS under its own kid, and a new JWT_SECRET_KEY /
    JWT_SECRET_KEY_ID; (2) once every token signed with the old key has expired (at most
    JWT_REFRESH_TOKEN_EXPIRES_SECONDS later), remove it from JWT_RETIRED_SIGNING_KEYS entirely.

    Returns (retired, errors): retired maps kid -> secret, never including current_kid itself.
    Errors name an entry by its position and never echo the kid: a swapped or malformed pair
    puts the secret there, and the errors are logged.
    """
    raw = environ.get("JWT_RETIRED_SIGNING_KEYS", "")
    errors = []
    retired = {}
    for position, pair in enumerate((p.strip() for p in raw.split(",")), 1):
        if not pair:
            continue
        if "=" not in pair:
            errors.append(f"JWT_RETIRED_SIGNING_KEYS entry #{position} must be kid=secret")
            continue
        kid, secret = pair.split("=", 1)
        kid, secret = kid.strip(), secret.strip()
        if not kid or not secret:
            errors.append(f"JWT_RETIRED_SIGNING_KEYS entry #{position} must be kid=secret, both non-empty")
            continue
        if kid == current_kid:
            errors.append(f"JWT_RETIRED_SIGNING_KEYS entry #{position} has the same kid as JWT_SECRET_KEY_ID")
            continue
        if kid in retired:
            errors.append(f"JWT_RETIRED_SIGNING_KEYS entry #{position} repeats the kid of an earlier entry")
            continue
        if production:
            problems = secret_problems(f"JWT_RETIRED_SIGNING_KEYS entry #{position}", secret)
            if problems:
                errors.extend(problems)
                continue
        retired[kid] = secret
    return retired, errors
