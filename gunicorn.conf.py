"""
Gunicorn settings for the api image (`-c /app/gunicorn.conf.py`).

The image has no shell, so the CMD cannot expand environment variables; this
file reads them instead. Defaults are the values the image always shipped with.
Every invalid value is reported at once and stops the boot.

    WEB_CONCURRENCY            worker processes             (default 2)
    GUNICORN_THREADS           threads per worker           (default 2)
    GUNICORN_TIMEOUT           worker request timeout, s    (default 120)
    GUNICORN_GRACEFUL_TIMEOUT  drain time on SIGTERM, s     (default 30)
    LOG_LEVEL                  DEBUG, INFO, WARNING, ERROR or CRITICAL   (default INFO)
    LOG_FORMAT                 text or json, for gunicorn's own logs too (default text)
    METRICS_PORT               serve /metrics on this internal port from the
                               gunicorn master (default: off, /metrics stays on 5000)
    METRICS_BIND               address that port listens on (default 0.0.0.0;
                               required in production when METRICS_PORT is set)

Prometheus runs in multiprocess mode: each worker writes its counters to files
under PROMETHEUS_MULTIPROC_DIR and a scrape aggregates them. Without this every
scrape would see one arbitrary worker's counters.
"""

import importlib.util
import ipaddress
import os
import re
import sys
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


def load_logs_module():
    """
    src/runtime/logs.py by file path: it imports nothing from the app, and importing it as
    src.runtime.logs would build the whole app in the master process.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src", "runtime", "logs.py")
    spec = importlib.util.spec_from_file_location("nexusdeploy_logs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_logs = load_logs_module()
_log_level, _log_format, _log_errors = _logs.parse_log_settings(os.environ)
if _log_errors:
    raise RuntimeError("Invalid gunicorn settings:\n" + "\n".join(f"  - {e}" for e in _log_errors))

bind = "0.0.0.0:5000"
worker_class = "gthread"
workers = _values["workers"]
threads = _values["threads"]
timeout = _values["timeout"]
graceful_timeout = _values["graceful_timeout"]
accesslog = "-"
errorlog = "-"
loglevel = _log_level.lower()
# With LOG_FORMAT=json gunicorn's error and access lines, and the app's own logs, are JSON too.
if _log_format == "json":
    logconfig_dict = _logs.gunicorn_logconfig(_log_level)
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


def read_metrics_bind(environ):
    """
    Return (address, error): the address the internal metrics port listens on.

    Outside production the default is every interface, because the scraper reaches the port over the pod's or the
    task's network and the metrics are unauthenticated: the port must never be published, forwarded or exposed by
    a load balancer. METRICS_BIND narrows it (for example to the pod address, or 127.0.0.1 when the scraper shares
    the namespace). In production, with METRICS_PORT set, it must be given: src/app.py's create_app makes the same
    check, and tests/runtime/test_metrics_bind_required.py keeps the two in agreement. Production is what
    src/config's environment_name() says: ENV unset or blank counts as production.
    """
    raw = (environ.get("METRICS_BIND") or "").strip()
    if not raw:
        production = ((environ.get("ENV") or "").strip() or "production") == "production"
        if production and (environ.get("METRICS_PORT") or "").strip():
            return None, (
                "METRICS_BIND is required in production when METRICS_PORT is set: name the address the internal "
                "metrics port listens on (the pod or task address, or 127.0.0.1)"
            )
        return "0.0.0.0", None  # nosec B104: see above, the port is internal by deployment, not by address
    try:
        ipaddress.ip_address(raw)
    except ValueError:
        return None, f"METRICS_BIND must be an IP address, got {raw!r}"
    return raw, None


_metrics_port, _metrics_error = read_metrics_port(os.environ)
_metrics_bind, _metrics_bind_error = read_metrics_bind(os.environ)
_metrics_errors = [message for message in (_metrics_error, _metrics_bind_error) if message]
if _metrics_errors:
    raise RuntimeError("Invalid gunicorn settings:\n  - " + "\n  - ".join(_metrics_errors))


# The files prometheus_client's multiprocess mode writes: counter_<pid>.db, histogram_<pid>.db,
# summary_<pid>.db and gauge_<mode>_<pid>.db. Nothing else is ever deleted.
_METRIC_FILE = re.compile(r"^(counter|histogram|summary|gauge_[a-z]+)_\d+\.db$")


def stale_metric_files(directory):
    """The files in ``directory`` that are metric files left by an earlier run."""
    return [name for name in os.listdir(directory) if _METRIC_FILE.match(name)]


def on_starting(server):
    """
    Start with no metric files: the ones left by a previous run in this container are stale.

    Only files with the names the metrics library writes are removed, so a PROMETHEUS_MULTIPROC_DIR that points at a
    directory holding anything else (a home directory, /app, a shared volume) loses nothing; what is not ours is
    reported and left alone.
    """
    directory = os.environ["PROMETHEUS_MULTIPROC_DIR"]
    os.makedirs(directory, exist_ok=True)
    stale = stale_metric_files(directory)
    for name in stale:
        os.remove(os.path.join(directory, name))
    others = sorted(set(os.listdir(directory)) - set(stale))
    if others:
        print(
            f"PROMETHEUS_MULTIPROC_DIR {directory} holds files that are not metric files and were left alone: "
            + ", ".join(others[:10])
            + (" ..." if len(others) > 10 else "")
            + ". Use a dedicated directory.",
            file=sys.stderr,
        )


def _load_by_path(name, relative_path):
    """
    Import a module from a file next to this one, without importing the ``src`` package: that package loads the
    whole app, which the master must not do before it forks its workers.
    """
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _queue_collector():
    """The queue-depth gauges, reading the broker the workers use, including a URL given as CELERY_BROKER_URL_FILE."""
    # A copy, so secrets read from files are not added to the master's own environment.
    environ = dict(os.environ)
    _load_by_path("nexusdeploy_secret_files", "src/config/secret_files.py").resolve_file_secrets(environ)
    return _load_by_path("nexusdeploy_queue_metrics", "src/runtime/queue_metrics.py").collector_from_env(environ)


def when_ready(server):
    """Serve aggregated metrics on an internal port, so /metrics need not be reachable on the public one."""
    if _metrics_port is None:
        return
    from prometheus_client import CollectorRegistry, multiprocess, start_http_server

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    registry.register(_queue_collector())
    start_http_server(_metrics_port, addr=_metrics_bind, registry=registry)


def child_exit(server, worker):
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
