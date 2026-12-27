"""The version has one source, src/version.py; a build stamp (VERSION) overrides it."""

import os
import subprocess
import sys
from pathlib import Path

import src
from src.version import __version__

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT = 'from src import create_app; print(create_app("testing").config["VERSION"])'


def _reported(version):
    env = {k: v for k, v in os.environ.items() if k not in ("VERSION", "TEST_DATABASE_URL")}
    env["ENV"] = "testing"
    if version is not None:
        env["VERSION"] = version
    out = subprocess.run([sys.executable, "-c", REPORT], cwd=REPO_ROOT, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_the_package_and_the_source_file_agree():
    assert src.__version__ == __version__ == "0.3.0"


def test_changelog_and_the_example_environment_name_the_same_version():
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{__version__}]" in changelog or f"## {__version__}" in changelog
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "VERSION=1.0.0" not in example


def test_an_unstamped_build_reports_the_source_version():
    assert _reported(None) == __version__


def test_the_docker_default_of_unknown_counts_as_unstamped():
    assert _reported("unknown") == __version__
    assert _reported("") == __version__


def test_a_stamp_overrides_the_source_version():
    assert _reported("v1.2.3-4-gabc1234") == "v1.2.3-4-gabc1234"
