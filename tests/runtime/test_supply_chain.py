"""Supply-chain guards (SA-26): hash-locked requirements, hash-checked installs, pinned CI tools, and a
.dockerignore that keeps non-runtime files out of the image.

These read repository files only; they never install anything.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LOCKS = ("requirements.txt", "requirements-dev.txt")
# Anything below must not travel into an image build context (SA-26).
NOT_FOR_THE_IMAGE = ("docs/", "scripts/", "loadtest/", "security-audit/", "*.md")


def _logical_lines(text):
    """Join backslash continuations so a requirement and its --hash options are one line."""
    return re.sub(r"\\\r?\n\s*", " ", text).splitlines()


def _requirements(name):
    out = []
    for line in _logical_lines((REPO / name).read_text(encoding="utf-8")):
        line = line.strip()
        if line and not line.startswith(("#", "-")):
            out.append(line)
    return out


@pytest.mark.parametrize("name", LOCKS)
def test_every_locked_requirement_is_pinned_exactly_and_hashed(name):
    lines = _requirements(name)
    assert lines, f"{name} lists no requirements"
    for line in lines:
        assert re.match(r"^[A-Za-z0-9._-]+==[^\s;]+", line), f"{name}: not an exact pin: {line}"
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), f"{name}: no --hash: {line[:60]}"


@pytest.mark.parametrize("name", LOCKS)
def test_a_lock_has_no_unhashed_include_or_url(name):
    text = (REPO / name).read_text(encoding="utf-8")
    for line in _logical_lines(text):
        line = line.strip()
        assert not re.match(r"^(-r|-c|-e|--requirement|--constraint|git\+|https?://)", line), f"{name}: {line}"


def test_the_runtime_lock_covers_every_direct_requirement_and_its_dependencies():
    locked = {re.split(r"==", line)[0].lower().replace("_", "-") for line in _requirements("requirements.txt")}
    direct = {
        re.split(r"[=<>~!]", line)[0].strip().lower().replace("_", "-") for line in _requirements("requirements.in")
    }
    assert direct <= locked, sorted(direct - locked)
    # Transitive dependencies are locked too, not only the direct list.
    assert {"werkzeug", "kombu", "urllib3"} <= locked
    # A dev tool never ships in an image.
    assert not {"pytest", "pytest-cov", "schemathesis"} & locked


def test_the_dev_lock_is_a_superset_of_the_runtime_lock_at_the_same_versions():
    runtime = dict(line.split()[0].split("==") for line in _requirements("requirements.txt"))
    dev = dict(line.split()[0].split("==") for line in _requirements("requirements-dev.txt"))
    assert {"pytest", "pytest-cov", "schemathesis"} <= set(dev)
    for name, version in runtime.items():
        assert dev.get(name) == version, f"{name}: runtime {version}, dev {dev.get(name)}"


def test_unused_packages_are_not_direct_requirements():
    direct = " ".join(_requirements("requirements.in")).lower()
    assert "python-dotenv" not in direct
    assert "python-dateutil" not in direct


def test_the_application_does_not_import_the_dropped_packages():
    for path in (REPO / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(dotenv|dateutil)\b", text, re.M), path


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.worker"])
def test_the_images_install_the_lock_with_hash_checking(dockerfile):
    text = (REPO / dockerfile).read_text(encoding="utf-8")
    installs = [line for line in _logical_lines(text) if "pip install" in line and "requirements" in line]
    assert installs, f"{dockerfile} installs no requirements"
    for line in installs:
        assert "--require-hashes" in line, line
        assert "-r requirements.txt" in line, line


def test_ci_installs_requirements_with_hash_checking():
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    installs = [line for line in text.splitlines() if re.search(r"pip install .*-r\s+requirements", line)]
    assert installs
    for line in installs:
        assert "--require-hashes" in line, line


def test_ci_lint_tools_are_pinned_exactly():
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    (line,) = [ln for ln in text.splitlines() if re.search(r"run:\s+pip install .*flake8", ln)]
    packages = line.split("pip install", 1)[1].split()
    assert packages
    for package in packages:
        assert re.fullmatch(r"[A-Za-z0-9._-]+==\d[\w.]*", package), f"unpinned CI tool: {package}"


def test_ci_lint_tools_match_the_pre_commit_hook_versions():
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    hooks = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    for tool, repo in (
        ("black", "psf/black"),
        ("isort", "PyCQA/isort"),
        ("flake8", "PyCQA/flake8"),
        ("bandit", "PyCQA/bandit"),
    ):
        rev = re.search(rf"repo: https://github.com/{repo}\s+rev: (\S+)", hooks).group(1)
        assert f"{tool}=={rev}" in ci, f"CI pins {tool} differently from .pre-commit-config.yaml ({rev})"


def test_pre_commit_hook_revisions_are_exact_tags():
    hooks = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    revs = re.findall(r"^\s+rev:\s+(\S+)", hooks, re.M)
    assert revs
    for rev in revs:
        assert re.fullmatch(r"v?\d+\.\d+\.\d+", rev), f"hook revision is not an exact version: {rev}"


def test_the_gitleaks_image_in_the_history_scan_is_pinned_by_digest():
    text = (REPO / ".github/workflows/pre-commit.yml").read_text(encoding="utf-8")
    image = re.search(r"GITLEAKS_IMAGE:\s*(\S+)", text).group(1)
    assert re.search(r"@sha256:[0-9a-f]{64}$", image), image


def _ignored(pattern):
    lines = [ln.strip() for ln in (REPO / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    return pattern in lines


@pytest.mark.parametrize("pattern", NOT_FOR_THE_IMAGE)
def test_dockerignore_keeps_non_runtime_files_out_of_the_image(pattern):
    assert _ignored(pattern), f".dockerignore does not list {pattern}"


def test_dockerignore_keeps_the_runtime_files_the_images_need():
    # Re-included or never listed: everything the images COPY or run must reach the build context.
    lines = [ln.strip() for ln in (REPO / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    for needed in (
        "src/",
        "src",
        "migrations/",
        "migrations",
        "gunicorn.conf.py",
        "entrypoint_worker.py",
        "healthcheck.py",
        "requirements.txt",
    ):
        assert needed not in lines, f".dockerignore excludes {needed}, which the image needs"
    # Every file those images read at runtime exists in the repository, so excluding a pattern cannot hide it.
    for name in ("gunicorn.conf.py", "entrypoint_worker.py", "healthcheck.py", "requirements.txt"):
        assert (REPO / name).is_file(), name
    assert (REPO / "migrations").is_dir() and (REPO / "src").is_dir()


def test_python_dotenv_is_a_dev_only_hashed_dependency():
    # The flask CLI loads .env through python-dotenv in a local run; an image must not carry it.
    dev = {line.split("==")[0].lower(): line for line in _requirements("requirements-dev.txt")}
    assert "python-dotenv" in dev
    assert re.search(r"--hash=sha256:[0-9a-f]{64}", dev["python-dotenv"])
    runtime = {line.split("==")[0].lower() for line in _requirements("requirements.txt")}
    assert "python-dotenv" not in runtime
    assert "python-dotenv" not in " ".join(_requirements("requirements.in")).lower()
    assert re.search(r"^python-dotenv==", (REPO / "requirements-dev.in").read_text(encoding="utf-8"), re.M)


def test_build_requirements_are_exact_pinned_and_hashed():
    # sdist-only packages (flasgger) build with these; an unhashed build backend would bypass the lock.
    text = (REPO / "requirements-build.txt").read_text(encoding="utf-8")
    lines = _requirements("requirements-build.txt")
    assert lines
    for line in lines:
        assert re.match(r"^[A-Za-z0-9_.-]+==\d+(\.\d+)*\s", line), f"build requirement is not an exact pin: {line}"
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), f"build requirement has no hash: {line}"
    assert {ln.split("==")[0].lower() for ln in lines} >= {"setuptools", "wheel"}
    assert "requirements-build.txt" not in (REPO / ".dockerignore").read_text(encoding="utf-8")
    assert text.strip()


@pytest.mark.parametrize("dockerfile", ("Dockerfile", "Dockerfile.worker"))
def test_images_install_the_hashed_build_backends_before_the_lock_without_build_isolation(dockerfile):
    text = "\n".join(
        ln for ln in _logical_lines((REPO / dockerfile).read_text(encoding="utf-8")) if not ln.lstrip().startswith("#")
    )
    build = text.find("--require-hashes -r requirements-build.txt")
    lock = text.find("-r requirements.txt")
    assert build != -1, f"{dockerfile} does not install requirements-build.txt with --require-hashes"
    assert lock != -1 and build < lock
    lock_cmd = [ln for ln in text.splitlines() if "-r requirements.txt" in ln][0]
    assert "--no-build-isolation" in lock_cmd and "--require-hashes" in lock_cmd
    assert "COPY requirements-build.txt" in text


def _ci_jobs():
    """ci.yml split into one chunk per job (a two-space-indented key under `jobs:`)."""
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    jobs = text.split("\njobs:\n", 1)[1]
    return [c for c in re.split(r"\n(?=  [A-Za-z0-9_-]+:\s*\n)", jobs)]


def test_ci_jobs_install_the_hashed_build_lock_before_the_dev_lock_without_build_isolation():
    # The dev lock holds the sdist-only flasgger: with build isolation pip would fetch unhashed backends.
    checked = 0
    for job in _ci_jobs():
        lines = [ln.strip() for ln in job.splitlines()]
        dev = [i for i, ln in enumerate(lines) if "-r requirements-dev.txt" in ln and "pip install" in ln]
        if not dev:
            continue
        checked += 1
        build = [i for i, ln in enumerate(lines) if "pip install" in ln and "-r requirements-build.txt" in ln]
        assert build, f"a CI job installs requirements-dev.txt without requirements-build.txt: {job[:60]!r}"
        assert "--require-hashes" in lines[build[0]]
        assert build[0] < dev[0]
        assert "--require-hashes" in lines[dev[0]] and "--no-build-isolation" in lines[dev[0]]
    assert checked == 3, f"expected both test jobs and schemathesis to install the dev lock, found {checked}"


def test_pip_is_pinned_in_the_hashed_build_lock_and_the_images_do_not_upgrade_it():
    lines = _requirements("requirements-build.txt")
    pip = [ln for ln in lines if ln.lower().startswith("pip==")]
    assert len(pip) == 1, "requirements-build.txt must pin pip exactly once"
    assert re.match(r"^pip==\d+(\.\d+)+\s", pip[0]) and re.search(r"--hash=sha256:[0-9a-f]{64}", pip[0])
    for dockerfile in ("Dockerfile", "Dockerfile.worker"):
        lines = _logical_lines((REPO / dockerfile).read_text(encoding="utf-8"))
        text = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))
        assert "--upgrade pip" not in text and "-U pip" not in text, f"{dockerfile} upgrades pip unpinned"
        first = [ln for ln in text.splitlines() if "pip install" in ln][0]
        assert "--require-hashes" in first and "-r requirements-build.txt" in first, dockerfile


def test_the_weekly_probe_covers_every_digest_pinned_image_in_ci_and_both_dockerfiles():
    text = (REPO / ".github/workflows/pinned-images.yml").read_text(encoding="utf-8")
    for source in (".github/workflows/ci.yml", "Dockerfile", "Dockerfile.worker"):
        assert source in text, f"pinned-images.yml does not probe {source}"
        assert "@sha256:" in (REPO / source).read_text(encoding="utf-8")
