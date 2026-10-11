import logging
from logging.config import fileConfig

from flask import current_app
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Alembic's default is to configure logging from the .ini file, which disables every existing logger and
# replaces the root handlers and level. Migrations run inside the Flask app, which has already set logging up,
# so that is only done when nothing has (and never at the cost of loggers that exist).
# fileConfig closes handlers it replaces, so it must not run once the app has attached any (the root
# logger or the app's own logger).
if not logging.getLogger().handlers and not logging.getLogger(current_app.name).handlers:
    fileConfig(config.config_file_name, disable_existing_loggers=False)
logger = logging.getLogger("alembic.env")


def get_engine():
    # init_db sets MIGRATIONS_DATABASE_URI (the master user's URL) so the tables are owned by that user and the
    # app's role holds no CREATE; every other caller migrates on the app's own connection.
    configured = current_app.config.get("MIGRATIONS_DATABASE_URI")
    if configured:
        return create_engine(configured, poolclass=NullPool)
    # Flask-SQLAlchemy 3 (pinned in requirements.txt); its get_engine() is deprecated.
    return current_app.extensions["migrate"].db.engine


def get_engine_url():
    # The password is hidden: this string is stored in the Alembic config, where a traceback or a debug print
    # could show it. The engine itself (get_engine) is what connects.
    configured = current_app.config.get("MIGRATIONS_DATABASE_URI")
    url = make_url(configured) if configured else current_app.extensions["migrate"].db.engine.url
    return url.render_as_string(hide_password=True).replace("%", "%%")


# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
config.set_main_option("sqlalchemy.url", get_engine_url())
target_db = current_app.extensions["migrate"].db

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def get_metadata():
    if hasattr(target_db, "metadatas"):
        return target_db.metadatas[None]
    return target_db.metadata


def run_migrations_offline():
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=get_metadata(), literal_binds=True)

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """

    # this callback is used to prevent an auto-migration from being generated
    # when there are no changes to the schema
    # reference: http://alembic.zzzcomputing.com/en/latest/cookbook.html
    def process_revision_directives(context, revision, directives):
        if getattr(config.cmd_opts, "autogenerate", False):
            script = directives[0]
            if script.upgrade_ops.is_empty():
                directives[:] = []
                logger.info("No changes in schema detected.")

    conf_args = current_app.extensions["migrate"].configure_args
    if conf_args.get("process_revision_directives") is None:
        conf_args["process_revision_directives"] = process_revision_directives

    connectable = get_engine()

    try:
        with connectable.connect() as connection:
            context.configure(connection=connection, target_metadata=get_metadata(), **conf_args)

            with context.begin_transaction():
                context.run_migrations()
    finally:
        if current_app.config.get("MIGRATIONS_DATABASE_URI"):
            connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
