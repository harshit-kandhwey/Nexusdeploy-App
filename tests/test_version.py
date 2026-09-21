import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

REPORT = """
from src import create_app
client = create_app("testing").test_client()
print(client.get("/").json["version"])
"""


def _reported(version=None):
    """The version a freshly started app reports, given the VERSION environment variable."""
    env = {k: v for k, v in os.environ.items() if k not in ("VERSION", "TEST_DATABASE_URL")}
    env["ENV"] = "testing"
    if version is not None:
        env["VERSION"] = version
    result = subprocess.run(
        [sys.executable, "-c", REPORT], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_a_stamped_environment_is_reported():
    assert _reported("v1.2.3-4-gabc1234") == "v1.2.3-4-gabc1234"


def test_an_unstamped_build_reports_unknown():
    assert _reported() == "unknown"
