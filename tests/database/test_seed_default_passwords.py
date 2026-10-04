"""Default seed passwords are public. In development they may seed only a local database, or when an
operator opts in with ALLOW_DEFAULT_SEED=true; a remote database with ENV=development must not get them."""

import pytest

from src.cli.init_db import seed_sample_data

SEED_VARS = ("SEED_ADMIN_PASSWORD", "SEED_MANAGER_PASSWORD", "SEED_DEV_PASSWORD", "ALLOW_DEFAULT_SEED")
REMOTE_URI = "postgresql://app:pw@db.internal.example:5432/nexusdeploy"
LOOPBACK_URI = "postgresql://app:pw@localhost:5432/nexusdeploy"


@pytest.fixture
def dev_env(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    for name in SEED_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_default_seed_passwords_are_refused_for_a_remote_database(app, dev_env):
    app.config["SQLALCHEMY_DATABASE_URI"] = REMOTE_URI
    with app.app_context():
        with pytest.raises(RuntimeError) as exc:
            seed_sample_data(app)
    assert "default seed passwords" in str(exc.value)


def test_the_explicit_opt_in_allows_default_passwords_on_a_remote_database(app, dev_env):
    dev_env.setenv("ALLOW_DEFAULT_SEED", "true")
    app.config["SQLALCHEMY_DATABASE_URI"] = REMOTE_URI
    with app.app_context():
        seed_sample_data(app)
        from src.models.user import User

        assert User.query.filter_by(username="admin").first() is not None


def test_default_seed_passwords_are_allowed_on_a_loopback_database(app, dev_env):
    app.config["SQLALCHEMY_DATABASE_URI"] = LOOPBACK_URI
    with app.app_context():
        seed_sample_data(app)
        from src.models.user import User

        assert User.query.filter_by(username="admin").first() is not None
