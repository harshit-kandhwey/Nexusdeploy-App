"""
CI-only (G7): create the schema and one admin user for the schemathesis job to fuzz against.

Deliberately not src/init_db.py: that tool expects DATABASE_URL plus master/app-role
credentials for a least-privilege production setup, which is the wrong shape for a disposable
CI database. This mirrors what tests/conftest.py's own `app` fixture already does for the
pytest suite (create_app("testing") + db.create_all()) against the same TEST_DATABASE_URL, not
a second schema-creation path.

Never imported by the app or the test suite; run only from .github/workflows/ci.yml.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.app import create_app  # noqa: E402
from src.extensions import db  # noqa: E402
from src.models.team import Team  # noqa: E402
from src.models.user import User  # noqa: E402

USERNAME = "schemathesis-fuzzer"
EMAIL = "schemathesis-fuzzer@example.com"


def main():
    password = os.environ["SCHEMATHESIS_FUZZ_PASSWORD"]

    app = create_app("testing")
    with app.app_context():
        db.create_all()

        if User.query.filter_by(username=USERNAME).first() is not None:
            print("schemathesis fixtures already seeded, skipping")
            return

        team = Team(name="Schemathesis Team")
        db.session.add(team)
        db.session.commit()

        admin = User(email=EMAIL, username=USERNAME, full_name="Schemathesis Fuzzer", role="admin", team_id=team.id)
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        print(f"seeded {USERNAME}")


if __name__ == "__main__":
    main()
