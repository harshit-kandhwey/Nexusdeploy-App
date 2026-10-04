"""
Run the application locally for development
Usage: ENV=development python -m src.run (from project root). Listens on http://127.0.0.1:5000 only.
"""

import sys

from . import create_app
from .config import environment_name

# Loopback only: the Werkzeug debugger (when DEBUG is on) is a code console for anyone who can reach the port.
HOST = "127.0.0.1"
PORT = 5000


def main():
    if environment_name() != "development":
        print("src.run is for local development only: set ENV=development.", file=sys.stderr)
        return 2
    app = create_app("development")
    # debug follows the app config (FLASK_DEBUG, off unless set), not a hard-coded True.
    app.run(host=HOST, port=PORT, debug=app.config["DEBUG"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
