"""Compatibility shim: kept so `-m src.queue_depth_check` (the documented ops
entrypoint, see INTEGRATION.md) still works after the module moved to
src/cli/queue_depth_check.py."""

import sys

from .cli.queue_depth_check import main

if __name__ == "__main__":
    sys.exit(main())
