"""
N2: running migrations must not change the process's logging. migrations/env.py used to call
logging.config.fileConfig, which disabled every existing logger (app.logger included) and replaced the root
handlers and level, so an app that migrated stopped logging.
"""

import logging

import pytest
from conftest import reset_schema

from src import create_app
from src.cli.init_db import create_schema
from src.extensions import db


@pytest.fixture
def fresh_app():
    """An app whose database has no tables, so create_schema really runs the migrations."""
    app = create_app("testing")
    app.logger.disabled = False
    yield app
    with app.app_context():
        reset_schema()
        db.engine.dispose()


def _logging_state(app):
    root = logging.getLogger()
    return {
        "root_level": root.level,
        "root_handlers": list(root.handlers),
        "app_logger_disabled": app.logger.disabled,
        "other_logger_disabled": logging.getLogger("nexusdeploy.test.probe").disabled,
    }


def test_running_a_migration_leaves_logging_as_it_was(fresh_app):
    logging.getLogger("nexusdeploy.test.probe")  # exists before the migration, as any module's logger does
    before = _logging_state(fresh_app)

    create_schema(fresh_app)

    assert _logging_state(fresh_app) == before


def test_the_app_still_logs_after_a_migration(fresh_app, caplog):
    create_schema(fresh_app)

    with caplog.at_level(logging.INFO, logger=fresh_app.logger.name):
        fresh_app.logger.info("still here")

    assert "still here" in caplog.text


def test_the_migration_did_run(fresh_app):
    """Guards the two tests above against passing because nothing happened."""
    create_schema(fresh_app)

    with fresh_app.app_context():
        assert db.session.execute(db.text("SELECT version_num FROM alembic_version")).scalar()


def test_the_migration_never_touches_the_flask_logger(fresh_app):
    """Reading app.logger creates its default handler as a side effect; env.py checks the logger by name instead."""
    from unittest.mock import PropertyMock, patch

    from flask import Flask

    with patch.object(Flask, "logger", new_callable=PropertyMock, side_effect=AssertionError("app.logger was read")):
        create_schema(fresh_app)
