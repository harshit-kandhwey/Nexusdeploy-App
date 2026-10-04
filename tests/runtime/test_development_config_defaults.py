"""The development config's debug and SQL echo are opt-in. Echo logs every statement with its bind
parameters (password hashes, emails), and debug turns on the interactive debugger, so a development
config reachable from a network must not get either by default."""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_debug_and_sql_echo_are_off_by_default():
    env = {k: v for k, v in os.environ.items() if k not in ("FLASK_DEBUG", "SQLALCHEMY_ECHO")}
    code = "from src.config import DevelopmentConfig as C; print(C.DEBUG, C.SQLALCHEMY_ECHO)"
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "False"]
