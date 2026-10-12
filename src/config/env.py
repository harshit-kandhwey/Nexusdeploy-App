"""
Numeric and enumerated settings read from the environment, parsed in one place.

A bare int(os.environ[...]) in a Config class body raises a ValueError at import time, before logging
is configured and naming only the Python error. These settings are instead read by create_app through
parse_env_settings, which reports every bad value at once, and the Config classes keep only the defaults
(ENV_DEFAULTS) so the two cannot disagree.
"""

import re

# name -> (default, minimum, maximum); maximum None means unbounded.
INT_SETTINGS = {
    "SMTP_PORT": (25, 1, 65535),
    "CLAMAV_PORT": (3310, 1, 65535),
    "CIRCUIT_BREAKER_FAILURE_THRESHOLD": (5, 1, None),
    "CIRCUIT_BREAKER_OPEN_SECONDS": (60, 1, None),
    "DUE_SOON_WINDOW_HOURS": (24, 1, None),
    "NOTIFICATION_RETENTION_DAYS": (90, 1, None),
    "ATTACHMENT_SCAN_TIMEOUT_MINUTES": (60, 1, None),
    "API_KEY_DEFAULT_DAYS": (90, 1, None),
    "API_KEY_MAX_DAYS": (365, 1, None),
    "API_KEY_MAX_ACTIVE": (10, 1, None),
    "HEALTH_CACHE_SECONDS": (5, 0, 3600),
    "READY_CACHE_SECONDS": (5, 0, 3600),
    "ATTACHMENT_QUOTA_BYTES": (1024**3, 1, None),
    "ATTACHMENT_UPLOADS_PER_HOUR": (60, 1, None),
    "PASSWORD_RESET_TTL_SECONDS": (1800, 1, None),
    "EMAIL_VERIFICATION_TTL_SECONDS": (48 * 3600, 1, None),
}

# name -> (default, allowed values or None for any non-blank text). Blank means unset.
STR_SETTINGS = {
    "STORAGE_S3_SSE": (None, ("AES256", "aws:kms", "aws:kms:dsse")),
}

ENV_DEFAULTS = {**{name: spec[0] for name, spec in INT_SETTINGS.items()}, **{n: s[0] for n, s in STR_SETTINGS.items()}}


def parse_env_settings(environ):
    """
    Returns (values, errors). `values` holds only the settings that are set and valid, so a default
    stays whatever the Config class says; every invalid value is reported, none silently defaulted.
    """
    values, errors = {}, []
    for name, (_default, minimum, maximum) in INT_SETTINGS.items():
        raw = environ.get(name)
        if raw is None or raw.strip() == "":
            continue
        try:
            # int() also converts non-ASCII digits and accepts "1_0" and "+5"; accept only the form the
            # documentation shows: an optional minus sign and ASCII digits.
            text = raw.strip()
            if not re.fullmatch(r"-?[0-9]+", text):
                raise ValueError
            value = int(text)
        except ValueError:
            errors.append(f"{name} must be an integer, got {raw!r}")
            continue
        if value < minimum or (maximum is not None and value > maximum):
            bound = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
            errors.append(f"{name} must be {bound}, got {value}")
            continue
        values[name] = value
    for name, (_default, choices) in STR_SETTINGS.items():
        raw = environ.get(name)
        if raw is None or raw.strip() == "":
            continue
        text = raw.strip()
        if choices is not None and text not in choices:
            errors.append(f"{name} must be one of {', '.join(choices)}, got {raw!r}")
            continue
        values[name] = text
    if not any(e.startswith(("API_KEY_DEFAULT_DAYS", "API_KEY_MAX_DAYS")) for e in errors):
        default_days = values.get("API_KEY_DEFAULT_DAYS", INT_SETTINGS["API_KEY_DEFAULT_DAYS"][0])
        max_days = values.get("API_KEY_MAX_DAYS", INT_SETTINGS["API_KEY_MAX_DAYS"][0])
        if default_days > max_days:
            errors.append("API_KEY_DEFAULT_DAYS must not be longer than API_KEY_MAX_DAYS")
    return values, errors
