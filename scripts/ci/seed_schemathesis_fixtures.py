"""
CI-only (G7): create the schema and one admin user for the schemathesis job to fuzz against.

Deliberately not src/init_db.py: that tool expects DATABASE_URL plus master/app-role
credentials for a least-privilege production setup, which is the wrong shape for a disposable
CI database. This mirrors what tests/conftest.py's own `app` fixture already does for the
pytest suite (create_app("testing") + db.create_all()) against the same TEST_DATABASE_URL, not
a second schema-creation path.

Never imported by the app or the test suite; run only from .github/workflows/ci.yml. ``--remove`` deletes the user again
(the job runs it at the end, so the credential has no life beyond the run).
"""

import os
import secrets
import sys

from sqlalchemy.exc import IntegrityError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.app import create_app  # noqa: E402
from src.extensions import db  # noqa: E402
from src.models.team import Team  # noqa: E402
from src.models.user import User  # noqa: E402

USERNAME = "schemathesis-fuzzer"
EMAIL = "schemathesis-fuzzer@example.com"


def remove(app):
    with app.app_context():
        user = User.query.filter_by(username=USERNAME).first()
        if user is None:
            print("no fuzz user to remove")
            return
        try:
            db.session.delete(user)
            db.session.commit()
            print(f"removed {USERNAME}")
        except IntegrityError:
            # The fuzzer's own requests left rows that refer to the user. Disable it and replace its password with
            # one nobody knows, which ends the credential's life just the same.
            db.session.rollback()
            user = User.query.filter_by(username=USERNAME).first()
            user.is_active = False
            user.set_password(secrets.token_hex(32))
            db.session.commit()
            print(f"{USERNAME} is referenced by other rows: disabled it and replaced its password")


def main(argv):
    app = create_app("testing")
    if "--remove" in argv:
        remove(app)
        return

    password = os.environ["SCHEMATHESIS_FUZZ_PASSWORD"]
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
    main(sys.argv[1:])
