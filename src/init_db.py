"""Compatibility shim: kept so `-m src.init_db` (the documented ops entrypoint,
see INTEGRATION.md) still works after the module moved to src/cli/init_db.py."""

from .cli.init_db import init_database

if __name__ == "__main__":
    init_database()
