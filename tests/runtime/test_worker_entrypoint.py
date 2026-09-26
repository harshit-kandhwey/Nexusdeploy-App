"""
The worker and beat images start through /entrypoint_worker.py, run as a script from the working directory
(/app), while the script itself sits in /. Python puts the script's directory on sys.path, not the working
directory, so `from src.config import ...` failed and neither image started from D15 until this was fixed.
No test ran the script the way the image does.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_entrypoint_finds_src_when_run_as_a_script_from_the_working_directory(tmp_path):
    script = tmp_path / "entrypoint_worker.py"  # elsewhere than the repo, as /entrypoint_worker.py is from /app
    shutil.copy(REPO_ROOT / "entrypoint_worker.py", script)
    env = {**os.environ, "SKIP_INIT_DB": "true", "ENV": "development", "PYTHONUNBUFFERED": "1"}  # as in the image
    env.pop("PYTHONPATH", None)

    # "this" is a module that prints and exits, standing in for `celery ...` after the entrypoint's own setup.
    result = subprocess.run(
        [sys.executable, str(script), "this"], cwd=REPO_ROOT, env=env, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert "Skipping init_db" in result.stdout
