"""
Gunicorn settings for the api image (`-c /app/gunicorn.conf.py`).

The image has no shell, so the CMD cannot expand environment variables; this
file reads them instead. Defaults are the values the image always shipped with.
Every invalid value is reported at once and stops the boot.

    WEB_CONCURRENCY            worker processes             (default 2)
    GUNICORN_THREADS           threads per worker           (default 2)
    GUNICORN_TIMEOUT           worker request timeout, s    (default 120)
    GUNICORN_GRACEFUL_TIMEOUT  drain time on SIGTERM, s     (default 30)
"""

import os

_SETTINGS = (
    ("WEB_CONCURRENCY", "workers", 2),
    ("GUNICORN_THREADS", "threads", 2),
    ("GUNICORN_TIMEOUT", "timeout", 120),
    ("GUNICORN_GRACEFUL_TIMEOUT", "graceful_timeout", 30),
)


def read_settings(environ):
    """Return ({gunicorn setting: value}, [error messages])."""
    values, errors = {}, []
    for var, name, default in _SETTINGS:
        raw = environ.get(var)
        if raw is None or raw.strip() == "":
            values[name] = default
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            errors.append(f"{var} must be an integer, got {raw!r}")
            continue
        if value < 1:
            errors.append(f"{var} must be at least 1, got {value}")
            continue
        values[name] = value
    return values, errors


_values, _errors = read_settings(os.environ)
if _errors:
    raise RuntimeError("Invalid gunicorn settings:\n" + "\n".join(f"  - {e}" for e in _errors))

bind = "0.0.0.0:5000"
worker_class = "gthread"
workers = _values["workers"]
threads = _values["threads"]
timeout = _values["timeout"]
graceful_timeout = _values["graceful_timeout"]
accesslog = "-"
errorlog = "-"
loglevel = "info"
