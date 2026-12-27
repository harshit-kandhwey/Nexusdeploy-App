"""
D18: access control, checked route by route.

The route table is compared with app.url_map in both directions, so a route added without deciding who may
call it fails here. Each route is then exercised as every kind of caller: nobody, a refresh token, a stale
token, a deactivated account, each role, and a member of another team.
"""

import re

import pytest
from flask_jwt_extended import create_access_token, create_refresh_token

from src.extensions import db
from src.models.api_key import ApiKey
from src.models.attachment import Attachment
from src.models.comment import Comment
from src.models.notification import Notification
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.user import User
from src.services.api_keys import hash_key

ANY = "any"  # any authenticated, active user
PUBLIC = "public"
REFRESH = "refresh"  # a refresh token, not an access token
ADMIN = ("admin",)
STAFF = ("admin", "manager")

# (method, rule) -> who may call it. The role gate is in the decorator; the entity's team is checked in the handler.
ROUTES = {
    ("POST", "/api/v1/auth/login"): PUBLIC,
    ("POST", "/api/v1/auth/register"): PUBLIC,
    ("POST", "/api/v1/auth/register/confirm"): PUBLIC,
    ("POST", "/api/v1/auth/refresh"): REFRESH,
    ("POST", "/api/v1/auth/password-reset/request"): PUBLIC,
    ("POST", "/api/v1/auth/password-reset/confirm"): PUBLIC,
    ("POST", "/api/v1/auth/verify-email/request"): ANY,
    ("POST", "/api/v1/auth/verify-email/confirm"): PUBLIC,
    ("POST", "/api/v1/auth/logout"): ANY,
    ("GET", "/api/v1/auth/me"): ANY,
    ("GET", "/api/v1/projects"): ANY,
    ("POST", "/api/v1/projects"): STAFF,
    ("GET", "/api/v1/projects/<int:project_id>"): ANY,
    ("GET", "/api/v1/projects/<int:project_id>/activity"): ANY,
    ("PUT", "/api/v1/projects/<int:project_id>"): STAFF,
    ("GET", "/api/v1/tasks"): ANY,
    ("POST", "/api/v1/tasks"): ANY,
    ("GET", "/api/v1/tasks/<int:task_id>"): ANY,
    ("GET", "/api/v1/tasks/<int:task_id>/subtasks"): ANY,
    ("PUT", "/api/v1/tasks/<int:task_id>"): ANY,
    ("DELETE", "/api/v1/tasks/<int:task_id>"): STAFF,
    ("GET", "/api/v1/tasks/<int:task_id>/comments"): ANY,
    ("POST", "/api/v1/tasks/<int:task_id>/comments"): ANY,
    ("GET", "/api/v1/tasks/<int:task_id>/attachments"): ANY,
    ("POST", "/api/v1/tasks/<int:task_id>/attachments"): ANY,
    ("GET", "/api/v1/tasks/<int:task_id>/watchers"): ANY,
    ("POST", "/api/v1/tasks/<int:task_id>/watch"): ANY,
    ("DELETE", "/api/v1/tasks/<int:task_id>/watch"): ANY,
    ("GET", "/api/v1/tasks/<int:task_id>/time-entries"): ANY,
    ("POST", "/api/v1/tasks/<int:task_id>/time-entries"): ANY,
    ("PUT", "/api/v1/time-entries/<int:entry_id>"): ANY,
    ("DELETE", "/api/v1/time-entries/<int:entry_id>"): ANY,
    ("GET", "/api/v1/attachments/<int:attachment_id>/download"): ANY,
    ("DELETE", "/api/v1/attachments/<int:attachment_id>"): STAFF,
    ("GET", "/api/v1/search"): ANY,
    ("GET", "/api/v1/analytics/workload"): STAFF,
    ("GET", "/api/v1/analytics/cycle-time"): STAFF,
    ("GET", "/api/v1/analytics/burndown"): STAFF,
    ("POST", "/api/v1/api-keys"): ANY,
    ("GET", "/api/v1/api-keys"): ANY,
    ("DELETE", "/api/v1/api-keys/<int:api_key_id>"): ANY,
    ("GET", "/api/v1/tasks/export"): ANY,
    ("POST", "/api/v1/tasks/import"): ANY,
    ("GET", "/api/v1/notifications"): ANY,
    ("PUT", "/api/v1/notifications/<int:notification_id>/read"): ANY,
    ("GET", "/api/v1/teams"): ANY,
    ("POST", "/api/v1/teams"): ADMIN,
    ("GET", "/api/v1/teams/<int:team_id>"): ANY,
    ("PUT", "/api/v1/teams/<int:team_id>"): ADMIN,
    ("GET", "/api/v1/users"): STAFF,
    ("GET", "/api/v1/users/<int:user_id>"): ANY,
    ("PUT", "/api/v1/users/<int:user_id>"): ANY,  # own profile; an admin may edit anyone
    ("DELETE", "/api/v1/users/<int:user_id>"): ADMIN,
    ("GET", "/api/v1/users/<int:user_id>/export"): ANY,  # own data; an admin may export anyone's
    ("POST", "/api/v1/users/<int:user_id>/erase"): ANY,  # own account; an admin may erase anyone's
}

# Not part of the API: probes, metrics and the API documentation. None of them returns application data.
OPERATIONAL = {
    "/",
    "/health",
    "/live",
    "/ready",
    "/metrics",
    "/apidocs/",
    "/apidocs/index.html",
    "/apispec_1.json",
    "/flasgger_static/<path:filename>",
    "/oauth2-redirect.html",
}

NOBODY = 999999  # an id no row has: an allowed caller gets 404, a denied one is refused first


def _fill(rule, ids):
    return re.sub(r"<int:(\w+)>", lambda m: str(ids[m.group(1)]), rule)


@pytest.fixture
def world(app):
    """Team A (admin, manager, developer, a project, a task, a comment), team B (manager, developer), a loner."""
    with app.app_context():
        team_a, team_b = Team(name="A"), Team(name="B")
        db.session.add_all([team_a, team_b])
        db.session.commit()

        def make(username, role, team):
            user = User(email=f"{username}@x.com", username=username, full_name=username, role=role, team_id=team)
            user.set_password("password123")
            db.session.add(user)
            db.session.commit()
            return user

        users = {
            "admin": make("admin_a", "admin", team_a.id),
            "manager": make("manager_a", "manager", team_a.id),
            "developer": make("dev_a", "developer", team_a.id),
            "manager_b": make("manager_b", "manager", team_b.id),
            "developer_b": make("dev_b", "developer", team_b.id),
            "loner": make("loner", "developer", None),
            "sleeper": make("sleeper", "developer", team_a.id),
        }
        project = Project(name="P", team_id=team_a.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=users["admin"].id)
        db.session.add(task)
        db.session.commit()
        db.session.add(Comment(content="c", task_id=task.id, author_id=users["admin"].id))
        attachment = Attachment(
            filename="f.pdf",
            storage_key="attachments/x/f.pdf",
            task_id=task.id,
            uploaded_by=users["admin"].id,
            scan_status="clean",
        )
        db.session.add(attachment)
        notification = Notification(user_id=users["admin"].id, event_type="task_assigned", title="t", body="b")
        db.session.add(notification)
        api_key = ApiKey(user_id=users["admin"].id, name="k", key_hash=hash_key("world-fixture-key"))
        db.session.add(api_key)
        entry = TimeEntry(task_id=task.id, user_id=users["developer"].id, minutes=10)
        db.session.add(entry)
        db.session.commit()

        def headers(user):
            token = create_access_token(identity=str(user.id), additional_claims={"tv": user.token_version})
            return {"Authorization": f"Bearer {token}"}

        auth = {name: headers(user) for name, user in users.items()}
        refresh = create_refresh_token(identity=str(users["developer"].id), additional_claims={"tv": 0})
        ids = {
            "project_id": project.id,
            "task_id": task.id,
            "team_id": team_a.id,
            "user_id": users["developer"].id,
            "user_ids": {name: u.id for name, u in users.items()},
            "team_b": team_b.id,
            "attachment_id": attachment.id,
            "notification_id": notification.id,
            "api_key_id": api_key.id,
            "entry_id": entry.id,
        }
        # The sleeper's token was issued while active; the account is disabled afterwards WITHOUT a
        # token_version bump, as a direct database change would.
        users["sleeper"].is_active = False
        db.session.commit()
        return {"auth": auth, "refresh": {"Authorization": f"Bearer {refresh}"}, "ids": ids}


def _call(client, method, rule, headers, ids, body=None):
    return client.open(_fill(rule, ids), method=method, headers=headers, json=body if body is not None else {})


# ── the table is the routes ──────────────────────────────────────────────────


def test_the_route_table_matches_the_app_exactly(app):
    api = {
        (m, r.rule)
        for r in app.url_map.iter_rules()
        if r.rule.startswith("/api/")
        for m in r.methods - {"HEAD", "OPTIONS"}
    }
    other = {
        r.rule
        for r in app.url_map.iter_rules()
        if not r.rule.startswith("/api/") and r.rule != "/static/<path:filename>"
    }

    assert api == set(
        ROUTES
    ), f"routes without a policy: {api - set(ROUTES)}; policies without a route: {set(ROUTES) - api}"
    assert other == OPERATIONAL, f"unclassified: {other - OPERATIONAL}; gone: {OPERATIONAL - other}"


# ── who is turned away before anything else ──────────────────────────────────

PROTECTED = [(m, r) for (m, r), who in ROUTES.items() if who != PUBLIC]
PROTECTED_BY_ACCESS_TOKEN = [(m, r) for (m, r) in PROTECTED if ROUTES[(m, r)] != REFRESH]


@pytest.mark.parametrize("method, rule", PROTECTED)
def test_no_token_is_a_401(client, world, method, rule):
    assert _call(client, method, rule, {}, world["ids"]).status_code == 401


@pytest.mark.parametrize("method, rule", PROTECTED)
def test_a_garbage_token_is_refused(client, world, method, rule):
    r = _call(client, method, rule, {"Authorization": "Bearer not-a-token"}, world["ids"])

    assert r.status_code in (401, 422)


@pytest.mark.parametrize("method, rule", PROTECTED_BY_ACCESS_TOKEN)
def test_a_refresh_token_is_not_an_access_token(client, world, method, rule):
    r = _call(client, method, rule, world["refresh"], world["ids"])

    assert r.status_code in (401, 422)


def test_an_access_token_is_not_a_refresh_token(client, world):
    r = client.post("/api/v1/auth/refresh", headers=world["auth"]["developer"])

    assert r.status_code in (401, 422)


@pytest.mark.parametrize("method, rule", PROTECTED_BY_ACCESS_TOKEN)
def test_a_token_from_before_a_password_change_or_deactivation_is_refused(app, client, world, method, rule):
    with app.app_context():
        user = db.session.get(User, world["ids"]["user_ids"]["developer"])
        user.token_version += 1
        db.session.commit()

    assert _call(client, method, rule, world["auth"]["developer"], world["ids"]).status_code == 401


# Ending your own session stays possible for a disabled account.
DISABLED_REFUSED = [(m, r) for (m, r) in PROTECTED_BY_ACCESS_TOKEN if (m, r) != ("POST", "/api/v1/auth/logout")]


@pytest.mark.parametrize("method, rule", DISABLED_REFUSED)
def test_a_deactivated_account_is_refused_even_with_an_unexpired_token(client, world, method, rule):
    r = _call(client, method, rule, world["auth"]["sleeper"], world["ids"])

    assert r.status_code == 403 and r.json["error"] == "Account is disabled"


# ── roles ────────────────────────────────────────────────────────────────────

ROLE_GATED = [(m, r, who) for (m, r), who in ROUTES.items() if isinstance(who, tuple)]
ROLES = ["developer", "manager", "admin"]


@pytest.mark.parametrize("method, rule, allowed", ROLE_GATED)
@pytest.mark.parametrize("role", ROLES)
def test_the_role_gate(client, world, method, rule, allowed, role):
    """An id that does not exist means a caller who passes the gate gets 404 and nothing is changed."""
    ids = {**world["ids"], "project_id": NOBODY, "task_id": NOBODY, "team_id": NOBODY, "user_id": NOBODY}

    r = _call(client, method, rule, world["auth"][role], ids)

    if role in allowed:
        assert r.status_code not in (401, 403), (method, rule, role, r.status_code)
    else:
        assert r.status_code == 403 and r.json["error"] == "Insufficient permissions"
        assert r.json["required_roles"] == list(allowed)


# ── team scoping ─────────────────────────────────────────────────────────────

SCOPED = [
    ("GET", "/api/v1/projects/<int:project_id>"),
    ("GET", "/api/v1/projects/<int:project_id>/activity"),
    ("PUT", "/api/v1/projects/<int:project_id>"),
    ("GET", "/api/v1/tasks/<int:task_id>"),
    ("GET", "/api/v1/tasks/<int:task_id>/subtasks"),
    ("PUT", "/api/v1/tasks/<int:task_id>"),
    ("DELETE", "/api/v1/tasks/<int:task_id>"),
    ("GET", "/api/v1/tasks/<int:task_id>/comments"),
    ("POST", "/api/v1/tasks/<int:task_id>/comments"),
    ("GET", "/api/v1/tasks/<int:task_id>/attachments"),
    ("POST", "/api/v1/tasks/<int:task_id>/attachments"),
    ("GET", "/api/v1/tasks/<int:task_id>/watchers"),
    ("POST", "/api/v1/tasks/<int:task_id>/watch"),
    ("DELETE", "/api/v1/tasks/<int:task_id>/watch"),
    ("GET", "/api/v1/tasks/<int:task_id>/time-entries"),
    ("POST", "/api/v1/tasks/<int:task_id>/time-entries"),
    ("PUT", "/api/v1/time-entries/<int:entry_id>"),
    ("DELETE", "/api/v1/time-entries/<int:entry_id>"),
    ("GET", "/api/v1/attachments/<int:attachment_id>/download"),
    ("DELETE", "/api/v1/attachments/<int:attachment_id>"),
]


@pytest.mark.parametrize("method, rule", SCOPED)
@pytest.mark.parametrize("who", ["manager_b", "developer_b", "loner"])
def test_another_teams_or_no_team_is_refused_the_entity(client, world, method, rule, who):
    r = _call(client, method, rule, world["auth"][who], world["ids"])

    if who == "developer_b" and ROUTES[(method, rule)] == STAFF or who == "loner" and ROUTES[(method, rule)] == STAFF:
        assert r.status_code == 403  # the role gate
    else:
        assert r.status_code == 404 and r.json == {"error": "Not found"}


@pytest.mark.parametrize("method, rule", [s for s in SCOPED if s[0] != "DELETE"])
@pytest.mark.parametrize("who", ["admin", "manager", "developer"])
def test_the_teams_own_members_and_admins_are_let_in(client, world, method, rule, who):
    r = _call(client, method, rule, world["auth"][who], world["ids"])

    if ROUTES[(method, rule)] == STAFF and who == "developer":
        assert r.status_code == 403 and r.json["error"] == "Insufficient permissions"
    else:
        assert r.status_code not in (401, 403), (method, rule, who, r.status_code, r.json)


def test_a_manager_of_another_team_cannot_delete_the_task_but_the_teams_manager_can(client, world):
    ids = world["ids"]
    assert client.delete(f"/api/v1/tasks/{ids['task_id']}", headers=world["auth"]["manager_b"]).status_code == 404
    assert client.delete(f"/api/v1/tasks/{ids['task_id']}", headers=world["auth"]["manager"]).status_code == 200


def test_creating_in_another_teams_project_or_team_is_refused(client, world):
    ids = world["ids"]
    task = {"title": "T", "project_id": ids["project_id"]}
    project = {"name": "P", "team_id": ids["team_id"]}

    for who, expected in (("developer_b", 403), ("manager_b", 403), ("loner", 403), ("developer", 201)):
        assert client.post("/api/v1/tasks", json=task, headers=world["auth"][who]).status_code == expected, who
    for who, expected in (("manager_b", 403), ("admin", 201), ("manager", 201)):
        assert client.post("/api/v1/projects", json=project, headers=world["auth"][who]).status_code == expected, who


def test_lists_show_only_the_callers_team_and_admins_see_everything(client, world):
    def titles(path, who, key):
        return client.get(path, headers=world["auth"][who]).json[key]

    assert len(titles("/api/v1/tasks", "developer", "tasks")) == 1
    assert titles("/api/v1/tasks", "developer_b", "tasks") == []
    assert titles("/api/v1/tasks", "loner", "tasks") == []
    assert len(titles("/api/v1/tasks", "admin", "tasks")) == 1
    assert len(titles("/api/v1/projects", "developer", "projects")) == 1
    assert titles("/api/v1/projects", "manager_b", "projects") == []
    assert titles("/api/v1/projects", "loner", "projects") == []


def test_a_task_filter_cannot_reach_another_teams_tasks(client, world):
    ids = world["ids"]
    r = client.get(f"/api/v1/tasks?project_id={ids['project_id']}", headers=world["auth"]["developer_b"])

    assert r.status_code == 200 and r.json["tasks"] == []


# ── users ────────────────────────────────────────────────────────────────────


def test_a_user_may_edit_only_themselves_unless_they_are_an_admin(client, world):
    ids = world["ids"]["user_ids"]
    put = lambda who, target: client.put(  # noqa: E731
        f"/api/v1/users/{ids[target]}", json={"full_name": "X"}, headers=world["auth"][who]
    )

    assert put("developer", "developer").status_code == 200
    assert put("developer", "developer_b").status_code == 403
    assert put("manager", "developer").status_code == 403  # a manager is not an admin
    assert put("admin", "developer_b").status_code == 200


def test_only_an_admin_can_change_a_role_and_a_developer_cannot_promote_themselves(app, client, world):
    ids = world["ids"]["user_ids"]
    client.put(f"/api/v1/users/{ids['developer']}", json={"role": "admin"}, headers=world["auth"]["developer"])

    with app.app_context():
        assert db.session.get(User, ids["developer"]).role == "developer"


def test_email_is_shown_to_staff_and_to_the_user_but_not_to_teammates_who_are_developers(client, world):
    ids = world["ids"]["user_ids"]
    show = (
        lambda who, target: "email"
        in client.get(f"/api/v1/users/{ids[target]}", headers=world["auth"][who]).json  # noqa: E731
    )

    assert show("developer", "developer") and show("manager", "developer") and show("admin", "developer")
    assert not show("developer", "manager")  # a teammate, so readable, but the address is for staff and the user


# ── the directory: your own team and nothing else, unless you are an admin ────

TEAM_A = {"admin_a", "manager_a", "dev_a", "sleeper"}
TEAM_B = {"manager_b", "dev_b"}


def _names(client, world, who, path="/api/v1/users"):
    return {u["username"] for u in client.get(path, headers=world["auth"][who]).json["users"]}


def test_a_manager_lists_only_their_own_teams_users_with_emails(client, world):
    r = client.get("/api/v1/users", headers=world["auth"]["manager"])

    assert {u["username"] for u in r.json["users"]} == TEAM_A and r.json["total"] == len(TEAM_A)
    assert all("email" in u for u in r.json["users"])
    assert _names(client, world, "manager_b") == TEAM_B


def test_an_admin_lists_every_user(client, world):
    assert _names(client, world, "admin") >= TEAM_A | TEAM_B | {"loner"}


def test_a_manager_with_no_team_lists_nobody(app, client, world):
    with app.app_context():
        db.session.get(User, world["ids"]["user_ids"]["manager"]).team_id = None
        db.session.commit()

    r = client.get("/api/v1/users", headers=world["auth"]["manager"])

    assert r.status_code == 200 and r.json["users"] == [] and r.json["total"] == 0


def test_teams_are_listed_and_read_only_for_your_own(client, world):
    ids = world["ids"]

    def own(who):
        return [t["id"] for t in client.get("/api/v1/teams", headers=world["auth"][who]).json["teams"]]

    assert own("developer") == [ids["team_id"]] and own("manager_b") == [ids["team_b"]]
    assert own("loner") == []
    assert len(own("admin")) == 2

    read = lambda who, team: client.get(f"/api/v1/teams/{team}", headers=world["auth"][who])  # noqa: E731
    assert read("developer", ids["team_id"]).status_code == 200
    for who in ("developer_b", "manager_b", "loner"):
        r = read(who, ids["team_id"])
        assert r.status_code == 404 and r.json == {"error": "Not found"}
    assert read("admin", ids["team_b"]).status_code == 200


def test_profiles_are_readable_for_yourself_and_your_own_team_only(client, world):
    ids = world["ids"]["user_ids"]
    read = lambda who, target: client.get(f"/api/v1/users/{ids[target]}", headers=world["auth"][who])  # noqa: E731

    assert read("developer", "developer").status_code == 200  # yourself
    assert read("developer", "manager").status_code == 200  # a teammate
    assert read("loner", "loner").status_code == 200  # yourself, with no team
    for who, target in (
        ("developer_b", "developer"),
        ("manager_b", "developer"),
        ("manager", "developer_b"),
        ("loner", "developer"),
    ):
        r = read(who, target)
        assert r.status_code == 404 and r.json == {"error": "Not found"}, (who, target)
    assert read("admin", "developer_b").status_code == 200


def test_a_user_with_no_team_cannot_read_other_users_with_no_team(app, client, world):
    with app.app_context():
        other = User(email="l2@x.com", username="loner2", full_name="L2", team_id=None)
        other.set_password("password123")
        db.session.add(other)
        db.session.commit()
        other_id = other.id

    assert client.get(f"/api/v1/users/{other_id}", headers=world["auth"]["loner"]).status_code == 404


# ── assignment stays inside the project's team ───────────────────────────────


def _task_body(world, who):
    ids = world["ids"]
    return {"title": "T", "project_id": ids["project_id"], "assignee_id": ids["user_ids"][who]}


def test_a_task_can_be_assigned_to_a_member_of_the_projects_team(client, world):
    r = client.post("/api/v1/tasks", json=_task_body(world, "manager"), headers=world["auth"]["developer"])

    assert r.status_code == 201 and r.json["assignee"]["username"] == "manager_a"


@pytest.mark.parametrize("assignee", ["developer_b", "manager_b", "loner"])
def test_a_task_cannot_be_assigned_to_someone_outside_the_projects_team(app, client, world, assignee):
    expected = {"error": "assignee_id must be an active member of the project's team"}

    create = client.post("/api/v1/tasks", json=_task_body(world, assignee), headers=world["auth"]["developer"])
    update = client.put(
        f"/api/v1/tasks/{world['ids']['task_id']}",
        json={"assignee_id": world["ids"]["user_ids"][assignee]},
        headers=world["auth"]["developer"],
    )

    assert create.status_code == 400 and create.json == expected
    assert update.status_code == 400 and update.json == expected
    with app.app_context():
        assert db.session.get(Task, world["ids"]["task_id"]).assignee_id is None
        assert Task.query.count() == 1


def test_an_admin_is_held_to_the_same_rule(client, world):
    r = client.post("/api/v1/tasks", json=_task_body(world, "developer_b"), headers=world["auth"]["admin"])

    assert r.status_code == 400


def test_a_task_that_already_has_an_outside_assignee_can_still_be_edited(app, client, world):
    """The rule applies when the assignee is set, so older data does not block unrelated edits."""
    with app.app_context():
        db.session.get(Task, world["ids"]["task_id"]).assignee_id = world["ids"]["user_ids"]["developer_b"]
        db.session.commit()

    r = client.put(
        f"/api/v1/tasks/{world['ids']['task_id']}", json={"title": "Renamed"}, headers=world["auth"]["developer"]
    )

    assert r.status_code == 200 and r.json["title"] == "Renamed"


def test_unassigning_is_always_allowed(client, world):
    client.put(
        f"/api/v1/tasks/{world['ids']['task_id']}",
        json={"assignee_id": world["ids"]["user_ids"]["manager"]},
        headers=world["auth"]["developer"],
    )

    r = client.put(
        f"/api/v1/tasks/{world['ids']['task_id']}", json={"assignee_id": None}, headers=world["auth"]["developer"]
    )

    assert r.status_code == 200 and r.json["assignee"] is None
