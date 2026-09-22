"""Compatibility shim: kept so `-m src.smoke_test` (the documented ops entrypoint,
see INTEGRATION.md) still works after the module moved to src/cli/smoke_test.py."""

import sys

from .cli.smoke_test import main

if __name__ == "__main__":
    sys.exit(main())
