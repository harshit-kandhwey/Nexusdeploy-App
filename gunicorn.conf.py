"""
Gunicorn settings for the api image (`-c /app/gunicorn.conf.py`).

The image has no shell, so the CMD cannot expand environment variables; this
file reads them instead. Defaults are the values the image always shipped with.
Every invalid value is reported at once and stops the boot.

    WEB_CONCURRENCY            worker processes             (default 2)
    GUNICORN_THREADS           threads per worker           (default 2)
    GUNICORN_TIMEOUT           worker request timeout, s    (default 120)
    GUNICORN_GRACEFUL_TIMEOUT  drain time on SIGTERM, s     (default 30)
    METRICS_PORT               serve /metrics on this internal port from the
                               gunicorn master (default: off, /metrics stays on 5000)

Prometheus runs in multiprocess mode: each worker writes its counters to files
under PROMETHEUS_MULTIPROC_DIR and a scrape aggregates them. Without this every
scrape would see one arbitrary worker's counters.
"""

import os
import tempfile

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
# gunicorn's control socket (for the gunicornc CLI, unused here) is created under the
# home directory, which is read-only when the root filesystem is: the boot logged an
# ERROR and carried on. Nothing uses it, so turn it off.
control_socket_disable = True

# Must be set before any worker imports the app: prometheus_client picks its storage
# when it is first imported, and the app defines its metrics at import time.
os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", os.path.join(tempfile.gettempdir(), "nexusdeploy-prometheus"))


def read_metrics_port(environ):
    """Return (port or None, error or None)."""
    raw = environ.get("METRICS_PORT")
    if raw is None or raw.strip() == "":
        return None, None
    try:
        port = int(raw.strip())
    except ValueError:
        return None, f"METRICS_PORT must be an integer, got {raw!r}"
    if not 1024 <= port <= 65535 or port == 5000:
        return None, f"METRICS_PORT must be between 1024 and 65535 and not 5000, got {port}"
    return port, None


_metrics_port, _metrics_error = read_metrics_port(os.environ)
if _metrics_error:
    raise RuntimeError(f"Invalid gunicorn settings:\n  - {_metrics_error}")


def on_starting(server):
    """Start with an empty metrics directory: files left by a previous run in this container are stale."""
    directory = os.environ["PROMETHEUS_MULTIPROC_DIR"]
    os.makedirs(directory, exist_ok=True)
    for name in os.listdir(directory):
        os.remove(os.path.join(directory, name))


def when_ready(server):
    """Serve aggregated metrics on an internal port, so /metrics need not be reachable on the public one."""
    if _metrics_port is None:
        return
    from prometheus_client import CollectorRegistry, multiprocess, start_http_server

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    start_http_server(_metrics_port, registry=registry)


def child_exit(server, worker):
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
