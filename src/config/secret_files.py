"""
File-mounted secrets: for each variable below, ``<NAME>_FILE`` may name a file whose contents are
the value (Kubernetes and Docker secret mounts, Vault agent, a cloud secret sidecar). The file is
read once at startup and put in ``os.environ[NAME]``, so the rest of the app reads the plain variable
and does not know where it came from.

Only these names are resolved: a broader rule would let any ``*_FILE`` variable in the environment
overwrite settings that are not secrets.
"""

from pathlib import Path

SECRET_VARIABLES = (
    "SECRET_KEY",
    "JWT_SECRET_KEY",
    "JWT_RETIRED_SIGNING_KEYS",
    "DATABASE_URL",
    "REDIS_URL",
    "RATELIMIT_REDIS_URL",
    "CELERY_BROKER_URL",
    "CELERY_RESULT_BACKEND",
    "DB_MASTER_PASSWORD",
    "DB_APP_PASSWORD",
    "SEED_ADMIN_PASSWORD",
    "SEED_MANAGER_PASSWORD",
    "SEED_DEV_PASSWORD",
    "SMOKE_PASSWORD",
    "SMTP_PASSWORD",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "WEBHOOK_SECRET",
)


def resolve_file_secrets(environ):
    """
    Copy each ``<NAME>_FILE`` file's contents into ``environ[NAME]``. Every problem is reported at
    once and none echoes a secret. A variable set both ways with different values is an error, not a
    precedence rule: which one a deploy meant is not something to guess. Set with the same value is
    fine, so it is safe to run again: a child process (the worker entrypoint runs init_db, then Celery)
    inherits both variables. Only trailing newlines are stripped (secret mounts usually end with one);
    other whitespace is part of the value.
    """
    errors = []
    for name in SECRET_VARIABLES:
        path = (environ.get(f"{name}_FILE") or "").strip()
        if not path:
            continue
        try:
            value = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"{name}_FILE: cannot read {path}: {exc.strerror}")
            continue
        except UnicodeDecodeError:
            errors.append(f"{name}_FILE: {path} is not UTF-8 text")
            continue
        value = value.rstrip("\r\n")
        if not value:
            errors.append(f"{name}_FILE: {path} is empty")
            continue
        existing = environ.get(name)
        if existing and existing != value:
            errors.append(f"{name} and {name}_FILE are both set with different values; set only one")
            continue
        environ[name] = value
    if errors:
        raise RuntimeError("Invalid secret files:\n" + "\n".join(f"  - {e}" for e in errors))
