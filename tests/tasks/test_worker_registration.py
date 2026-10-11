import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# What `celery -A src.celery_worker:celery worker` does at start-up: import the app
# module, then import the modules named in the `imports` setting.
REGISTERED = """
from src.celery_worker import celery
celery.loader.import_default_modules()
print(",".join(sorted(name for name in celery.tasks if name.startswith("tasks."))))
"""


def _registered_in_a_fresh_worker():
    env = {k: v for k, v in os.environ.items() if k != "TEST_DATABASE_URL"}
    env.update(ENV="testing")
    result = subprocess.run(
        [sys.executable, "-c", REGISTERED], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().split(",")


def test_a_fresh_worker_knows_every_task_the_api_dispatches():
    """The API imports its tasks lazily inside view functions, so a worker that only imports the
    app never registered them and discarded every message with KeyError ('unregistered task')."""
    assert _registered_in_a_fresh_worker() == [
        "tasks.cleanup_stale_attachment_scans",
        "tasks.deliver_webhook",
        "tasks.flag_overdue_tasks",
        "tasks.purge_old_notifications",
        "tasks.refresh_workload_analytics",
        "tasks.retry_pending_deletions",
        "tasks.scan_attachment",
        "tasks.send_comment_notification",
        "tasks.send_due_soon_digest",
        "tasks.send_mention_notification",
        "tasks.send_password_reset_email",
        "tasks.send_registration_email",
        "tasks.send_task_assignment_email",
        "tasks.send_verification_email",
    ]
