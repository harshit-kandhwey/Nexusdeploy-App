"""
The worker and beat images start through /entrypoint_worker.py, run as a script from the working directory
(/app), while the script itself sits in /. Python puts the script's directory on sys.path, not the working
directory, so `from src.config import ...` failed and neither image started from D15 until this was fixed.
No test ran the script the way the image does.

The application directory is found from the script's own location (and the image's /app), never from the
working directory: a `src` package planted in the directory the process starts in must not shadow the real one.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _application(tmp_path):
    """A copy of the script beside a copy of src/, as in /app."""
    root = tmp_path / "app"
    root.mkdir()
    shutil.copytree(REPO_ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO_ROOT / "entrypoint_worker.py", root / "entrypoint_worker.py")
    return root


def _run(script, cwd):
    env = {**os.environ, "SKIP_INIT_DB": "true", "ENV": "development", "PYTHONUNBUFFERED": "1"}  # as in the image
    env.pop("PYTHONPATH", None)
    # "this" is a module that prints and exits, standing in for `celery ...` after the entrypoint's own setup.
    return subprocess.run([sys.executable, str(script), "this"], cwd=cwd, env=env, capture_output=True, text=True)


def test_the_entrypoint_finds_src_beside_the_script_whatever_the_working_directory(tmp_path):
    root = _application(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    result = _run(root / "entrypoint_worker.py", cwd=elsewhere)

    assert result.returncode == 0, result.stderr
    assert "Skipping init_db" in result.stdout


def test_a_src_package_in_the_working_directory_is_not_imported(tmp_path):
    root = _application(tmp_path)
    planted = tmp_path / "planted"
    (planted / "src").mkdir(parents=True)
    (planted / "src" / "__init__.py").write_text("raise RuntimeError('planted package was imported')\n")

    result = _run(root / "entrypoint_worker.py", cwd=planted)

    assert result.returncode == 0, result.stderr
    assert "planted" not in result.stdout + result.stderr


@pytest.mark.skipif(os.path.isdir("/app/src"), reason="the image's own /app is a valid fallback here")
def test_without_an_application_it_stops_with_a_message(tmp_path):
    alone = tmp_path / "alone"
    alone.mkdir()
    shutil.copy(REPO_ROOT / "entrypoint_worker.py", alone / "entrypoint_worker.py")
    # a src in the working directory is exactly what must not be picked up
    (tmp_path / "cwd" / "src").mkdir(parents=True)
    (tmp_path / "cwd" / "src" / "__init__.py").write_text("")

    result = _run(alone / "entrypoint_worker.py", cwd=tmp_path / "cwd")

    assert result.returncode == 1
    assert "was not found" in result.stderr


def test_the_master_database_credentials_do_not_reach_the_worker(tmp_path):
    root = _application(tmp_path)
    (root / "probe_env.py").write_text(
        "import os\nprint('LEFT=' + ','.join(sorted(k for k in os.environ if k.startswith('DB_MASTER'))))\n"
        "print('KEEP=' + os.environ.get('DATABASE_URL', ''))\n"
    )
    secret_file = tmp_path / "master-password"
    secret_file.write_text("master-secret-value")
    env = {
        **os.environ,
        "SKIP_INIT_DB": "true",
        "ENV": "development",
        "DB_MASTER_USER": "postgres",
        "DB_MASTER_PASSWORD": "master-secret-value",
        "DB_MASTER_PASSWORD_FILE": str(secret_file),
        "DATABASE_URL": "postgresql://app@db/app",
    }
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, str(root / "entrypoint_worker.py"), "probe_env"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "LEFT=\n" in result.stdout
    assert "master-secret-value" not in result.stdout + result.stderr
    assert "KEEP=postgresql://app@db/app" in result.stdout
