"""SA-14: JWT_RETIRED_SIGNING_KEYS holds secrets, so it can be given as a file like the other secrets."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config.secret_files import SECRET_VARIABLES, resolve_file_secrets

REPO = Path(__file__).resolve().parents[2]
PAIRS = "old=k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU,older=Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"


def test_the_name_is_in_the_list():
    assert "JWT_RETIRED_SIGNING_KEYS" in SECRET_VARIABLES


def test_a_file_becomes_the_variable(tmp_path):
    path = tmp_path / "retired"
    path.write_text(PAIRS + "\n", encoding="utf-8")
    environ = {"JWT_RETIRED_SIGNING_KEYS_FILE": str(path)}

    resolve_file_secrets(environ)

    assert environ["JWT_RETIRED_SIGNING_KEYS"] == PAIRS


def test_both_forms_with_different_values_are_refused(tmp_path):
    path = tmp_path / "retired"
    path.write_text(PAIRS, encoding="utf-8")
    environ = {"JWT_RETIRED_SIGNING_KEYS": "x=y", "JWT_RETIRED_SIGNING_KEYS_FILE": str(path)}

    with pytest.raises(RuntimeError, match="JWT_RETIRED_SIGNING_KEYS and JWT_RETIRED_SIGNING_KEYS_FILE"):
        resolve_file_secrets(environ)


def test_the_app_verifies_with_a_retired_key_read_from_a_file(tmp_path):
    path = tmp_path / "retired"
    path.write_text(PAIRS + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "JWT_RETIRED_SIGNING_KEYS"}
    env["JWT_RETIRED_SIGNING_KEYS_FILE"] = str(path)
    code = (
        "from src import create_app\n" "app = create_app('testing')\n" "print(sorted(app.config['JWT_SIGNING_KEYS']))\n"
    )

    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("['old', 'older', 'primary']")
