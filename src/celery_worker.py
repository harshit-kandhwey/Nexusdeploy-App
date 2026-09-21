"""
Celery worker entry point
"""

from . import create_app
from .config import environment_name
from .extensions import celery  # noqa: F401

# Pass ENV explicitly so production validation runs for workers too.
# If ENV=production and SECRET_KEY is missing, the worker logs a clear
# STARTUP FAILED message before raising RuntimeError.
app = create_app(environment_name())
app.app_context().push()
