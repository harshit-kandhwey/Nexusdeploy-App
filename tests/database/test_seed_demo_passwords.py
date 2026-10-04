"""seed_demo's shared password: never printed, read from SEED_DEMO_PASSWORD, and the built-in default
only seeds a local database (or with ALLOW_DEFAULT_SEED=true), as the admin seed does."""

from unittest.mock import MagicMock, patch

import pytest

from src.cli import seed_demo

SMALL = ["--teams", "1", "--users-per-team", "2", "--projects-per-team", "1", "--tasks-per-project", "1"]
REMOTE = "postgresql://app:pw@db.internal.example:5432/nexusdeploy"
LOCAL = "postgresql://app:pw@localhost:5432/nexusdeploy"


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    monkeypatch.delenv("SEED_DEMO_PASSWORD", raising=False)
    monkeypatch.delenv("ALLOW_DEFAULT_SEED", raising=False)

    def _run(uri, args=SMALL):
        app = MagicMock()
        app.config = {"SQLALCHEMY_DATABASE_URI": uri}
        seed_patch = patch.object(seed_demo, "seed", return_value={"teams": 1})
        with patch("src.create_app", return_value=app), seed_patch as seed:
            code = seed_demo.main(list(args))
        return code, seed

    return monkeypatch, _run


@pytest.mark.parametrize("via_flag", [False, True])
def test_the_shared_password_is_not_printed(run, capsys, via_flag):
    monkeypatch, _run = run
    args = SMALL + ["--password", "demo-secret-xyz-123"] if via_flag else SMALL
    if not via_flag:
        monkeypatch.setenv("SEED_DEMO_PASSWORD", "demo-secret-xyz-123")
    code, seed = _run(LOCAL, args)
    out = capsys.readouterr()
    assert code == 0 and seed.called
    assert "demo-secret-xyz-123" not in out.out + out.err


def test_the_built_in_password_is_refused_for_a_remote_database(run, capsys):
    _, _run = run
    code, seed = _run(REMOTE)
    assert code == 2
    seed.assert_not_called()
    assert "default demo password" in capsys.readouterr().err


def test_the_opt_in_allows_the_built_in_password_on_a_remote_database(run):
    monkeypatch, _run = run
    monkeypatch.setenv("ALLOW_DEFAULT_SEED", "true")
    code, seed = _run(REMOTE)
    assert code == 0 and seed.called
