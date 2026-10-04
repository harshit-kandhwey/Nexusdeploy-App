"""
Bulk demo data for load tests and demos, so a measurement runs against a database of a realistic size.

    python -m src.cli.seed_demo [--teams N] [--users-per-team N] [--projects-per-team N]
                                [--tasks-per-project N] [--comments-per-task N] [--password TEXT]
                                [--random-seed N]

In a container, override the command to `-m src.cli.seed_demo ...` on any image that has the app's environment
(the api image, for example). It is not part of the deployment contract, and it refuses to run when ENV names
production: this writes fake accounts that share one password.

Every name carries a `load-` prefix, and a team that already exists is skipped, so a second run adds only the
teams that are missing. Each team gets one manager and the rest developers. Tasks, and the people assigned to
them, stay inside their project's team, as the API requires. All users share --password (the default is for local
use only), and its hash is computed once, so seeding thousands of users does not spend minutes in bcrypt.
"""

import argparse
import os
import random
import sys
from datetime import timedelta

from ..config import environment_name
from ..models.types import utcnow

DEFAULT_PASSWORD = "LoadTest-Passw0rd!"
PREFIX = "load"
EMAIL_DOMAIN = "load.example.com"
STATUSES = ("todo", "in_progress", "done")
STATUS_WEIGHTS = (5, 3, 2)
PRIORITIES = ("low", "medium", "high")
CHUNK = 1000


def build_parser():
    parser = argparse.ArgumentParser(prog="python -m src.cli.seed_demo", description=__doc__.split("\n\n")[0])
    parser.add_argument("--teams", type=int, default=5)
    parser.add_argument("--users-per-team", type=int, default=10)
    parser.add_argument("--projects-per-team", type=int, default=3)
    parser.add_argument("--tasks-per-project", type=int, default=50)
    parser.add_argument("--comments-per-task", type=int, default=2)
    parser.add_argument(
        "--password",
        default=None,
        help="shared by every seeded user; prefer SEED_DEMO_PASSWORD (a flag can show up in shell history)",
    )
    parser.add_argument("--random-seed", type=int, default=1, help="same value, same data")
    return parser


def usernames_for(team_number, users_per_team):
    """The login names of a team's users, first the manager."""
    return [f"{PREFIX}-t{team_number:03d}-u{index:03d}" for index in range(1, users_per_team + 1)]


def _add_in_chunks(session, objects):
    for start in range(0, len(objects), CHUNK):
        end = start + CHUNK
        session.add_all(objects[start:end])
        session.flush()


def seed(options):
    """Create the data inside the current app context and return how many rows of each kind were added."""
    from ..extensions import db
    from ..models.comment import Comment
    from ..models.project import Project
    from ..models.task import Task
    from ..models.team import Team
    from ..models.user import User

    now = utcnow()
    added = {"teams": 0, "users": 0, "projects": 0, "tasks": 0, "comments": 0}

    hasher = User(email="hash@example.com", username="hash")
    hasher.set_password(resolve_password(options))
    password_hash = hasher.password_hash

    for team_number in range(1, options.teams + 1):
        team_name = f"{PREFIX}-team-{team_number:03d}"
        if db.session.execute(db.select(Team.id).filter_by(name=team_name)).first():
            continue
        # One generator per team, seeded from the team's number: a team skipped because it already
        # exists must not shift the random draws for the teams after it.
        rng = random.Random(f"{options.random_seed}:{team_number}")
        team = Team(name=team_name, description="Seeded by src.cli.seed_demo")
        db.session.add(team)
        db.session.flush()

        members = [
            User(
                email=f"{name}@{EMAIL_DOMAIN}",
                username=name,
                full_name=f"Load User {name}",
                password_hash=password_hash,
                role="manager" if index == 0 else "developer",
                team_id=team.id,
            )
            for index, name in enumerate(usernames_for(team_number, options.users_per_team))
        ]
        _add_in_chunks(db.session, members)

        projects = [
            Project(name=f"{team_name} project {number}", team_id=team.id)
            for number in range(1, options.projects_per_team + 1)
        ]
        _add_in_chunks(db.session, projects)

        tasks = []
        for project in projects:
            for number in range(1, options.tasks_per_project + 1):
                status = rng.choices(STATUSES, STATUS_WEIGHTS)[0]
                tasks.append(
                    Task(
                        title=f"Task {number} of {project.name}",
                        description="Seeded task",
                        status=status,
                        priority=rng.choice(PRIORITIES),
                        project_id=project.id,
                        creator_id=rng.choice(members).id,
                        assignee_id=rng.choice(members).id,
                        due_date=now + timedelta(days=rng.randint(-10, 30)),
                        completed_at=now if status == "done" else None,
                    )
                )
        _add_in_chunks(db.session, tasks)

        comments = [
            Comment(content=f"Comment {number} on {task.title}", task_id=task.id, author_id=rng.choice(members).id)
            for task in tasks
            for number in range(1, options.comments_per_task + 1)
        ]
        _add_in_chunks(db.session, comments)
        db.session.commit()

        added["teams"] += 1
        added["users"] += len(members)
        added["projects"] += len(projects)
        added["tasks"] += len(tasks)
        added["comments"] += len(comments)
    return added


def resolve_password(options):
    """The shared password: --password, then SEED_DEMO_PASSWORD, then the public built-in default."""
    return options.password or os.environ.get("SEED_DEMO_PASSWORD") or DEFAULT_PASSWORD


def main(argv=None):
    options = build_parser().parse_args(argv)
    for name in ("teams", "users_per_team", "projects_per_team", "tasks_per_project", "comments_per_task"):
        if getattr(options, name) < 0:
            print(f"--{name.replace('_', '-')} must not be negative", file=sys.stderr)
            return 2
    if options.users_per_team < 1 and options.tasks_per_project * options.projects_per_team > 0:
        print("--users-per-team must be at least 1 when tasks are requested", file=sys.stderr)
        return 2

    # Checked before the app is built, so a production environment is refused without touching its database.
    environment = environment_name()
    if environment == "production":
        print("Refusing to seed demo accounts: ENV is production (or unset). Set ENV=development.", file=sys.stderr)
        return 2

    from .. import create_app
    from .init_db import _is_local_database

    app = create_app(environment)
    # The built-in password is public: it seeds only a local database, or on an explicit opt-in.
    is_local = _is_local_database(app.config["SQLALCHEMY_DATABASE_URI"])
    if resolve_password(options) == DEFAULT_PASSWORD and not is_local:
        if os.environ.get("ALLOW_DEFAULT_SEED", "").strip().lower() != "true":
            print(
                "Refusing to seed with the default demo password into a non-local database. "
                "Set SEED_DEMO_PASSWORD, or ALLOW_DEFAULT_SEED=true for a throwaway environment.",
                file=sys.stderr,
            )
            return 2

    with app.app_context():
        added = seed(options)
    print(", ".join(f"{count} {kind}" for kind, count in added.items()) + " added")
    print(f"Log in as {usernames_for(1, 1)[0]} (manager) or any {PREFIX}-tNNN-uNNN, with the seed password (not shown)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
