"""
K2: <NAME>_FILE secrets. A file's contents become the plain variable before any setting is read.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config.secret_files import SECRET_VARIABLES, resolve_file_secrets

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return str(path)


def test_a_file_becomes_the_variable(tmp_path):
    environ = {"SECRET_KEY_FILE": _write(tmp_path, "sk", "s3cret-value")}

    resolve_file_secrets(environ)

    assert environ["SECRET_KEY"] == "s3cret-value"


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\n\n"])
def test_only_trailing_newlines_are_stripped(tmp_path, ending):
    environ = {"DB_APP_PASSWORD_FILE": _write(tmp_path, "pw", " pa ss \t" + ending)}

    resolve_file_secrets(environ)

    assert environ["DB_APP_PASSWORD"] == " pa ss \t"


def test_a_variable_without_a_file_is_left_alone():
    environ = {"SECRET_KEY": "from-env"}

    resolve_file_secrets(environ)

    assert environ == {"SECRET_KEY": "from-env"}


def test_a_blank_file_variable_is_ignored():
    environ = {"SECRET_KEY_FILE": "  "}

    resolve_file_secrets(environ)

    assert "SECRET_KEY" not in environ


def test_a_name_outside_the_list_is_not_resolved(tmp_path):
    environ = {"LOG_LEVEL_FILE": _write(tmp_path, "l", "DEBUG")}

    resolve_file_secrets(environ)

    assert "LOG_LEVEL" not in environ


def test_setting_both_with_different_values_is_an_error_that_does_not_echo_them(tmp_path):
    environ = {"SECRET_KEY": "from-env-VALUE", "SECRET_KEY_FILE": _write(tmp_path, "sk", "from-file-VALUE")}

    with pytest.raises(RuntimeError) as raised:
        resolve_file_secrets(environ)

    message = str(raised.value)
    assert "SECRET_KEY and SECRET_KEY_FILE are both set with different values" in message
    assert "VALUE" not in message
    assert environ["SECRET_KEY"] == "from-env-VALUE"


def test_setting_both_with_the_same_value_is_fine(tmp_path):
    environ = {"SECRET_KEY": "same", "SECRET_KEY_FILE": _write(tmp_path, "sk", "same\n")}

    resolve_file_secrets(environ)

    assert environ["SECRET_KEY"] == "same"


def test_running_it_twice_is_safe_because_a_child_process_inherits_both_variables(tmp_path):
    """The worker entrypoint resolves, then runs init_db and Celery as children that resolve again."""
    environ = {"SECRET_KEY_FILE": _write(tmp_path, "sk", "value\n")}

    resolve_file_secrets(environ)
    resolve_file_secrets(environ)

    assert environ["SECRET_KEY"] == "value"


def test_a_child_process_of_a_resolving_process_starts(tmp_path):
    env = {**os.environ, "SECRET_KEY_FILE": _write(tmp_path, "sk", "value\n")}
    env.pop("SECRET_KEY", None)
    child = "import src.config, os; print(os.environ['SECRET_KEY'])"
    code = (
        "import subprocess, sys\n"
        "import src.config\n"
        f"child = {child!r}\n"
        "run = subprocess.run([sys.executable, '-c', child], capture_output=True, text=True, check=True)\n"
        "print(run.stdout.strip())\n"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO_ROOT, env=env)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "value"


def test_a_missing_file_is_an_error(tmp_path):
    environ = {"SECRET_KEY_FILE": str(tmp_path / "nope")}

    with pytest.raises(RuntimeError, match="SECRET_KEY_FILE: cannot read"):
        resolve_file_secrets(environ)


def test_a_directory_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="SECRET_KEY_FILE: cannot read"):
        resolve_file_secrets({"SECRET_KEY_FILE": str(tmp_path)})


def test_an_empty_file_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="is empty"):
        resolve_file_secrets({"SECRET_KEY_FILE": _write(tmp_path, "sk", "\n")})


def test_a_binary_file_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="not UTF-8"):
        resolve_file_secrets({"SECRET_KEY_FILE": _write(tmp_path, "sk", b"\xff\xfe\x00")})


def test_every_problem_is_reported_at_once(tmp_path):
    environ = {
        "SECRET_KEY_FILE": str(tmp_path / "nope"),
        "DB_APP_PASSWORD_FILE": _write(tmp_path, "empty", ""),
        "SMTP_PASSWORD": "x",
        "SMTP_PASSWORD_FILE": _write(tmp_path, "smtp", "y"),
    }

    with pytest.raises(RuntimeError) as raised:
        resolve_file_secrets(environ)

    message = str(raised.value)
    assert "SECRET_KEY_FILE" in message and "DB_APP_PASSWORD_FILE" in message and "SMTP_PASSWORD" in message


def test_the_list_names_every_secret_the_contract_documents():
    for name in (
        "SECRET_KEY",
        "JWT_SECRET_KEY",
        "DATABASE_URL",
        "DB_MASTER_PASSWORD",
        "SEED_ADMIN_PASSWORD",
        "SMOKE_PASSWORD",
    ):
        assert name in SECRET_VARIABLES


def test_importing_the_config_resolves_files_before_the_settings_read_them(tmp_path):
    """The Config classes read the environment when they are defined, so the files must be read first."""
    env = {
        **os.environ,
        "SECRET_KEY_FILE": _write(tmp_path, "sk", "value-from-a-file\n"),
        "DATABASE_URL_FILE": _write(tmp_path, "db", "postgresql://u:p@h/d\n"),
    }
    env.pop("SECRET_KEY", None)
    env.pop("DATABASE_URL", None)
    code = "from src.config import ProductionConfig as C; print(C.SECRET_KEY); print(C.SQLALCHEMY_DATABASE_URI)"

    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO_ROOT, env=env, check=True
    )

    assert result.stdout.split() == ["value-from-a-file", "postgresql://u:p@h/d"]
