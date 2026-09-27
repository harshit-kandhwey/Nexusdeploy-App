from unittest.mock import patch

import pytest

from src.cli import seed_demo
from src.extensions import db
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


def _options(*args):
    return seed_demo.build_parser().parse_args(list(args))


SMALL = ("--teams", "2", "--users-per-team", "3", "--projects-per-team", "2", "--tasks-per-project", "4")


def test_it_creates_the_requested_amount_of_data(app):
    added = seed_demo.seed(_options(*SMALL, "--comments-per-task", "2"))

    assert added == {"teams": 2, "users": 6, "projects": 4, "tasks": 16, "comments": 32}
    assert Team.query.count() == 2
    assert User.query.count() == 6
    assert Project.query.count() == 4
    assert Task.query.count() == 16
    assert Comment.query.count() == 32


def test_a_second_run_adds_nothing(app):
    seed_demo.seed(_options(*SMALL))

    assert seed_demo.seed(_options(*SMALL)) == {"teams": 0, "users": 0, "projects": 0, "tasks": 0, "comments": 0}
    assert Task.query.count() == 16


def test_a_larger_second_run_adds_only_the_missing_teams(app):
    seed_demo.seed(_options(*SMALL))

    added = seed_demo.seed(
        _options("--teams", "3", "--users-per-team", "3", "--projects-per-team", "2", "--tasks-per-project", "4")
    )

    assert added["teams"] == 1
    assert Team.query.count() == 3


def test_every_task_and_its_people_belong_to_the_projects_team(app):
    """The API refuses an assignee from another team (ADR 0007); the seed data must obey the same rule."""
    seed_demo.seed(_options(*SMALL))

    for task in Task.query.all():
        team_id = task.project.team_id
        assert task.assignee.team_id == team_id
        assert task.creator.team_id == team_id


def test_each_team_has_one_manager_and_developers(app):
    seed_demo.seed(_options(*SMALL))

    for team in Team.query.all():
        assert sorted(user.role for user in team.members) == ["developer", "developer", "manager"]


def test_a_seeded_user_can_log_in_with_the_shared_password(app, client):
    seed_demo.seed(_options(*SMALL, "--password", "Another-Passw0rd!"))
    username = seed_demo.usernames_for(1, 3)[1]

    good = client.post("/api/v1/auth/login", json={"username": username, "password": "Another-Passw0rd!"})
    bad = client.post("/api/v1/auth/login", json={"username": username, "password": seed_demo.DEFAULT_PASSWORD})

    assert good.status_code == 200
    assert bad.status_code == 401


def test_the_same_random_seed_gives_the_same_data(app):
    def snapshot():
        return [(t.title, t.status, t.priority, t.assignee_id, t.creator_id) for t in Task.query.order_by(Task.id)]

    seed_demo.seed(_options(*SMALL, "--random-seed", "7"))
    first = snapshot()
    db.session.remove()
    db.drop_all()
    db.create_all()

    seed_demo.seed(_options(*SMALL, "--random-seed", "7"))

    assert snapshot() == first
    assert len({row[1] for row in first}) > 1  # the statuses really vary, so the comparison says something


def test_it_refuses_to_run_in_production_and_does_not_touch_the_app(monkeypatch, capsys):
    monkeypatch.setenv("ENV", "production")

    with patch("src.create_app") as build:
        assert seed_demo.main(list(SMALL)) == 2

    build.assert_not_called()
    assert "ENV is production" in capsys.readouterr().err


def test_an_unset_environment_counts_as_production(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)

    with patch("src.create_app") as build:
        assert seed_demo.main(list(SMALL)) == 2

    build.assert_not_called()


@pytest.mark.parametrize("args", [["--teams", "-1"], ["--users-per-team", "0"]])
def test_impossible_sizes_are_refused(monkeypatch, args):
    monkeypatch.setenv("ENV", "development")

    with patch("src.create_app") as build:
        assert seed_demo.main(args) == 2

    build.assert_not_called()
