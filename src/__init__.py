"""
NexusDeploy Project Management API
Main application package
"""

from .app import create_app
from .extensions import celery, db
from .version import __version__

__all__ = ["__version__", "create_app", "db", "celery"]
