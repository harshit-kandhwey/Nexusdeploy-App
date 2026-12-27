"""
D15/D16: an unset ENV means production in every entrypoint, an unknown ENV stops startup with a
clear message, and the environment the app reports is the config it actually loaded.
"""

import importlib
import os
import sys
from unittest.mock import patch

import pytest

from src import create_app
from src.config import environment_name


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_or_blank_env_is_production(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ENV", raising=False)
    else:
        monkeypatch.setenv("ENV", value)

    assert environment_name() == "production"


@pytest.mark.parametrize("value", ["development", "testing", "staging"])
def test_a_set_env_is_used_as_given(monkeypatch, value):
    monkeypatch.setenv("ENV", f" {value} ")

    assert environment_name() == value


def test_an_unknown_env_stops_startup_and_lists_the_valid_ones():
    with pytest.raises(RuntimeError, match="Unknown ENV 'staging'") as exc:
        create_app("staging")

    assert "development" in str(exc.value) and "production" in str(exc.value)


def test_the_reported_environment_is_the_loaded_config(app):
    assert app.config["ENV"] == "testing"


def test_the_default_config_reports_development():
    assert create_app("default").config["ENV"] == "development"


def test_the_reported_environment_ignores_the_env_variable(monkeypatch):
    """It used to echo ENV even when a different config was loaded (the testing config refuses ENV=production)."""
    monkeypatch.setenv("ENV", "development")

    assert create_app("testing").config["ENV"] == "testing"


def test_seeding_is_skipped_when_env_is_unset(app, monkeypatch, capsys):
    """A deploy that forgot ENV must not seed default credentials."""
    from src.cli.init_db import seed_sample_data
    from src.models.user import User

    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("SEED_DB", raising=False)

    seed_sample_data(app)

    with app.app_context():
        assert User.query.count() == 0
    assert "ENV=production" in capsys.readouterr().out


@pytest.fixture
def entrypoints_restored():
    """Reloading an entrypoint rebuilds its module-level app (and a refused start-up leaves it half built);
    put both back as an ordinary testing start-up leaves them, so the next test sees a normal module."""
    yield
    with patch.dict(os.environ, {"ENV": "testing"}):
        for name in ("src.wsgi", "src.celery_worker"):
            if name in sys.modules:
                importlib.reload(sys.modules[name])


@pytest.mark.parametrize("name", ["src.wsgi", "src.celery_worker"])
def test_entrypoints_use_the_env_variable(monkeypatch, name, entrypoints_restored):
    monkeypatch.setenv("ENV", "testing")

    assert importlib.reload(importlib.import_module(name)).app.config["ENV"] == "testing"


@pytest.mark.parametrize("name", ["src.wsgi", "src.celery_worker"])
def test_entrypoints_start_as_production_when_env_is_unset(monkeypatch, name, entrypoints_restored):
    """Production validation runs, so a deploy with nothing configured fails instead of running dev settings."""
    monkeypatch.setenv("ENV", "testing")  # for the first import, which may be this one
    module = importlib.import_module(name)
    for var in ("ENV", "SECRET_KEY", "JWT_SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)

    with pytest.raises(RuntimeError, match="Production startup failed"):
        importlib.reload(module)
