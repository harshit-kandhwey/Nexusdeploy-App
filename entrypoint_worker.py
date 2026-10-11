#!/usr/bin/env python3
# ─────────────────────────────────────────────────────────────────
# Worker entrypoint — runs init_db before starting Celery. Idempotent,
# safe on every startup. Python, not bash: no shell in the distroless
# image. See Ephemeral-Deploy's docs/design-decisions.md#distroless-runtime-images.
# ─────────────────────────────────────────────────────────────────
import os
import subprocess
import sys


# Run as a script (/entrypoint_worker.py), Python puts the script's directory first on sys.path, not the
# working directory (/app), so `src` would not be found. The application directory is resolved here, from the
# script's own location and the image's /app, never from the working directory: a `src` package planted in
# whatever directory the process happens to start in must not shadow the real one.
def _application_directory():
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (here, "/app"):
        if os.path.isfile(os.path.join(candidate, "src", "__init__.py")):
            return candidate
    print(f"The application (src/) was not found beside {here} or in /app", file=sys.stderr)
    sys.exit(1)


APP_DIR = _application_directory()
sys.path.insert(0, APP_DIR)
# Every later `python -m ...` (init_db, celery) puts the working directory first on its path as well.
os.chdir(APP_DIR)

from src.config import environment_name  # noqa: E402


def main() -> None:
    print("=== Worker Entrypoint ===")
    print(f"ENV: {environment_name()}")

    skip_init_db = os.environ.get("SKIP_INIT_DB", "").lower() == "true"
    db_master_user = os.environ.get("DB_MASTER_USER", "")
    db_master_password = os.environ.get("DB_MASTER_PASSWORD", "")

    if skip_init_db:
        # Beat shares this image/entrypoint and starts at the same time as
        # the worker — without this both would race to init the same DB.
        # The worker stays the sole initialiser.
        print("Skipping init_db (SKIP_INIT_DB=true — another service owns initialisation)")
    elif db_master_user and db_master_password:
        # Master creds are absent in local docker-compose (uses the
        # postgres superuser directly) — that's the only other branch.
        print("Running database init...")
        # Hard failure, not swallowed: every init step is idempotent, so a
        # failure here means a real fault, and ECS's restart-and-retry
        # (plus the health gate) is the right way to handle it.
        result = subprocess.run([sys.executable, "-m", "src.init_db"])
        if result.returncode != 0:
            print("DB init failed — refusing to start the worker without a usable schema", file=sys.stderr)
            sys.exit(1)
        print("DB init complete")
    else:
        print("Skipping init_db (DB_MASTER_USER not set — local dev mode)")

    # The worker serves tasks for the rest of its life and needs only DATABASE_URL: the privileged credentials
    # were for init_db above, so they are not handed on to the process that handles user data. execv passes
    # the environment as it is now.
    for name in ("DB_MASTER_USER", "DB_MASTER_PASSWORD", "DB_MASTER_PASSWORD_FILE", "DB_MASTER_USER_FILE"):
        os.environ.pop(name, None)
    print("Starting Celery worker...")
    argv = sys.argv[1:]
    if not argv:
        print("No command given to exec", file=sys.stderr)
        sys.exit(1)
    # Run as a module (no console-script binary exists here) via execv, not
    # subprocess.run, so celery replaces this process (PID 1) and gets
    # SIGTERM directly. See Ephemeral-Deploy's docs/design-decisions.md#distroless-runtime-images.
    os.execv(sys.executable, [sys.executable, "-m"] + argv)


if __name__ == "__main__":
    main()
