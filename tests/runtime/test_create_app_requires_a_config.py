"""create_app() has no default config name: a call with no argument would silently build the development
config, with its public signing key and debug on. Every entrypoint passes the environment explicitly."""

import inspect

from src import create_app


def test_create_app_has_no_default_config_name():
    parameter = inspect.signature(create_app).parameters["config_name"]
    assert parameter.default is inspect.Parameter.empty
