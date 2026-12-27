"""The test configuration writes attachments to a private directory, not a fixed, guessable path."""

import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from src.config import TestingConfig

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_root_is_a_directory_that_exists_and_is_stable_within_a_run():
    root = TestingConfig.STORAGE_LOCAL_ROOT

    assert os.path.isdir(root)
    assert TestingConfig.STORAGE_LOCAL_ROOT == root


def test_the_root_is_not_the_old_fixed_path():
    fixed = os.path.join(tempfile.gettempdir(), "nexusdeploy-test-storage")
    assert TestingConfig.STORAGE_LOCAL_ROOT != fixed


def test_only_the_owner_can_use_the_directory():
    if os.name != "posix":
        return  # Windows has no permission bits to check
    assert stat.S_IMODE(os.stat(TestingConfig.STORAGE_LOCAL_ROOT).st_mode) == 0o700


def test_each_process_gets_its_own_directory_and_removes_it_on_exit():
    code = "from src.config import TestingConfig; print(TestingConfig.STORAGE_LOCAL_ROOT)"
    first = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    second = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()

    assert first != second
    assert not os.path.exists(first) and not os.path.exists(second)


def test_importing_the_configuration_creates_no_directory(tmp_path):
    # a production process imports the configuration; the directory is made only when the testing root is read.
    # A temp directory of its own: parallel test workers create theirs in the shared one.
    env = {**os.environ, "TMPDIR": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path)}
    subprocess.run(
        [sys.executable, "-c", "import src.config"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=True
    )

    assert not list(tmp_path.glob("nexusdeploy-test-storage-*"))
