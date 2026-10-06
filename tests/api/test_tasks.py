import pytest

from src.extensions import db
from src.models.project import Project
from src.models.team import Team
from src.models.user import User


def _manager_in_other_team(client):
    """Create a second team with its own manager and return that manager's auth headers."""
    with client.application.app_context():
        other_team = Team(name="Other Team")
        db.session.add(other_team)
        db.session.commit()
        mgr = User(
            email="othermgr@test.com",
            username="othermgr",
            full_name="Other Manager",
            role="manager",
            team_id=other_team.id,
        )
        mgr.set_password("manager123")
        db.session.add(mgr)
        db.session.commit()
    login = client.post("/api/v1/auth/login", json={"username": "othermgr", "password": "manager123"})
    return {"Authorization": f'Bearer {login.json["access_token"]}'}


@pytest.fixture
def project_id(client, auth_headers):
    """auth_headers already created the team — create a project in that team"""
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="Test Project", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def task_id(client, auth_headers, project_id):
    """Create a task and return its ID"""
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "Existing Task",
            "description": "Already exists",
            "priority": "medium",
            "project_id": project_id,
        },
    )
    assert response.status_code == 201, response.json
    return response.json["id"]


# --- CREATE ---


def test_create_task(client, auth_headers, project_id):
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "Test Task",
            "description": "This is a test task",
            "priority": "high",
            "project_id": project_id,
        },
    )
    assert response.status_code == 201
    assert response.json["title"] == "Test Task"
    assert response.json["priority"] == "high"
    assert response.json["status"] == "todo"


def test_create_task_missing_fields(client, auth_headers):
    response = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "No Project"})
    assert response.status_code == 400


def test_create_task_unauthenticated(client, project_id):
    response = client.post("/api/v1/tasks", json={"title": "Test Task", "project_id": project_id})
    assert response.status_code == 401


# --- LABELS (G4) ---


def test_create_task_with_labels(client, auth_headers, project_id):
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "T", "project_id": project_id, "labels": [" Bug ", "urgent", "bug"]},
    )
    assert response.status_code == 201
    assert response.json["labels"] == ["Bug", "urgent"]  # trimmed, case-insensitive dedup


def test_create_task_with_no_labels_defaults_to_empty_list(client, auth_headers, project_id):
    response = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id})
    assert response.status_code == 201 and response.json["labels"] == []


def test_create_task_with_too_many_labels_is_400(client, auth_headers, project_id):
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "T", "project_id": project_id, "labels": [f"l{i}" for i in range(21)]},
    )
    assert response.status_code == 400


def test_update_task_labels(client, auth_headers, task_id):
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"labels": ["feature", "p1"]})
    assert response.status_code == 200 and response.json["labels"] == ["feature", "p1"]


def test_clearing_labels_with_an_empty_list(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"labels": ["feature"]})

    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"labels": []})

    assert response.status_code == 200 and response.json["labels"] == []


def test_not_sending_labels_on_update_leaves_them_unchanged(client, auth_headers, project_id):
    created = client.post(
        "/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id, "labels": ["kept"]}
    ).json

    response = client.put(f"/api/v1/tasks/{created['id']}", headers=auth_headers, json={"title": "Renamed"})

    assert response.status_code == 200 and response.json["labels"] == ["kept"]


# --- READ ---


def test_get_tasks(client, auth_headers):
    response = client.get("/api/v1/tasks", headers=auth_headers)
    assert response.status_code == 200
    assert "tasks" in response.json
    assert "total" in response.json
    assert "pages" in response.json
    assert "current_page" in response.json


def test_get_tasks_filter_by_status(client, auth_headers, task_id):
    response = client.get("/api/v1/tasks?status=todo", headers=auth_headers)
    assert response.status_code == 200
    for task in response.json["tasks"]:
        assert task["status"] == "todo"


def test_get_tasks_filter_by_priority(client, auth_headers, task_id):
    response = client.get("/api/v1/tasks?priority=medium", headers=auth_headers)
    assert response.status_code == 200
    for task in response.json["tasks"]:
        assert task["priority"] == "medium"


def test_get_tasks_pagination(client, auth_headers, project_id):
    for i in range(3):
        client.post(
            "/api/v1/tasks",
            headers=auth_headers,
            json={"title": f"Task {i}", "project_id": project_id},
        )

    response = client.get("/api/v1/tasks?page=1&per_page=2", headers=auth_headers)
    assert response.status_code == 200
    assert len(response.json["tasks"]) <= 2
    assert response.json["total"] >= 3


def test_get_single_task(client, auth_headers, task_id):
    response = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert response.status_code == 200
    assert response.json["id"] == task_id
    assert "comments" in response.json


def test_get_nonexistent_task(client, auth_headers):
    response = client.get("/api/v1/tasks/99999", headers=auth_headers)
    assert response.status_code == 404


# --- UPDATE ---


def test_update_task_title(client, auth_headers, task_id):
    response = client.put(
        f"/api/v1/tasks/{task_id}",
        headers=auth_headers,
        json={"title": "Updated Title"},
    )
    assert response.status_code == 200
    assert response.json["title"] == "Updated Title"


def test_update_task_status(client, auth_headers, task_id):
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    assert response.status_code == 200
    assert response.json["status"] == "in_progress"


def test_update_task_status_to_done_sets_completed_at(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "done"})
    assert response.status_code == 200
    assert response.json["status"] == "done"
    assert response.json["completed_at"] is not None


# --- STATUS WORKFLOW (G4) ---


def test_status_cannot_skip_ahead(client, auth_headers, task_id):
    """todo -> done directly, skipping in_progress and in_review, is not a valid move."""
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "done"})
    assert response.status_code == 400


def test_status_cannot_skip_backward(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})

    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "todo"})
    assert response.status_code == 400


def test_status_can_move_back_one_step_for_a_correction(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})

    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    assert response.status_code == 200
    assert response.json["status"] == "in_progress"


def test_status_can_reopen_from_done(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "done"})

    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    assert response.status_code == 200
    assert response.json["status"] == "in_progress"


def test_status_cannot_jump_from_done_to_in_review(client, auth_headers, task_id):
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})
    client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "done"})

    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "in_review"})
    assert response.status_code == 400


def test_setting_status_to_its_current_value_is_a_no_op(client, auth_headers, task_id):
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"status": "todo"})
    assert response.status_code == 200
    assert response.json["status"] == "todo"


def test_an_invalid_transition_leaves_the_task_unchanged(client, auth_headers, task_id):
    """A rejected move must not also touch a field earlier in the same request body."""
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"title": "Renamed", "status": "done"})
    assert response.status_code == 400

    get = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert get.json["title"] == "Existing Task"
    assert get.json["status"] == "todo"


def test_update_task_priority(client, auth_headers, task_id):
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"priority": "critical"})
    assert response.status_code == 200
    assert response.json["priority"] == "critical"


# --- DELETE ---


def test_delete_task_as_developer_forbidden(client, auth_headers, task_id):
    response = client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert response.status_code == 403


def test_delete_task_as_admin(client, admin_headers, auth_headers, task_id):
    response = client.delete(f"/api/v1/tasks/{task_id}", headers=admin_headers)
    assert response.status_code == 200

    get = client.get(f"/api/v1/tasks/{task_id}", headers=admin_headers)
    assert get.status_code == 404


def test_delete_task_cross_team_manager_forbidden(client, auth_headers, task_id):
    # A manager of a different team must not be able to delete this team's task,
    # even though the manager role passes the role gate.
    other_headers = _manager_in_other_team(client)
    response = client.delete(f"/api/v1/tasks/{task_id}", headers=other_headers)
    assert response.status_code == 404

    # The task still exists for its own team.
    get = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert get.status_code == 200


def test_delete_task_same_team_manager_allowed(client, manager_headers, task_id):
    # A manager of the task's own team can delete it.
    response = client.delete(f"/api/v1/tasks/{task_id}", headers=manager_headers)
    assert response.status_code == 200


# --- SUBTASKS (G4) ---


def test_create_subtask(client, auth_headers, project_id, task_id):
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": task_id},
    )
    assert response.status_code == 201, response.json
    assert response.json["parent_task_id"] == task_id

    parent = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert parent.json["subtask_count"] == 1


def test_create_subtask_in_a_different_project_is_400(client, auth_headers, project_id, task_id):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        other_project = Project(name="Other Project", team_id=user.team_id)
        db.session.add(other_project)
        db.session.commit()
        other_project_id = other_project.id

    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": other_project_id, "parent_task_id": task_id},
    )
    assert response.status_code == 400


def test_a_subtask_cannot_itself_have_a_subtask(client, auth_headers, project_id, task_id):
    sub = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": task_id},
    )
    sub_id = sub.json["id"]

    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Grandchild", "project_id": project_id, "parent_task_id": sub_id},
    )
    assert response.status_code == 400


def test_a_task_with_subtasks_cannot_become_a_subtask(client, auth_headers, project_id, task_id):
    other = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Other", "project_id": project_id},
    )
    other_id = other.json["id"]
    client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": other_id},
    )

    response = client.put(f"/api/v1/tasks/{other_id}", headers=auth_headers, json={"parent_task_id": task_id})
    assert response.status_code == 400


def test_a_task_cannot_be_its_own_parent(client, auth_headers, task_id):
    response = client.put(f"/api/v1/tasks/{task_id}", headers=auth_headers, json={"parent_task_id": task_id})
    assert response.status_code == 400


def test_reparent_via_update(client, auth_headers, project_id, task_id):
    other = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Other", "project_id": project_id},
    )
    other_id = other.json["id"]

    response = client.put(f"/api/v1/tasks/{other_id}", headers=auth_headers, json={"parent_task_id": task_id})
    assert response.status_code == 200
    assert response.json["parent_task_id"] == task_id


def test_clearing_parent_task_id(client, auth_headers, project_id, task_id):
    sub = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": task_id},
    )
    sub_id = sub.json["id"]

    response = client.put(f"/api/v1/tasks/{sub_id}", headers=auth_headers, json={"parent_task_id": None})
    assert response.status_code == 200
    assert response.json["parent_task_id"] is None


def test_get_subtasks(client, auth_headers, project_id, task_id):
    client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub 1", "project_id": project_id, "parent_task_id": task_id},
    )
    client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub 2", "project_id": project_id, "parent_task_id": task_id},
    )

    response = client.get(f"/api/v1/tasks/{task_id}/subtasks", headers=auth_headers)
    assert response.status_code == 200
    assert response.json["count"] == 2
    assert {t["title"] for t in response.json["subtasks"]} == {"Sub 1", "Sub 2"}


def test_deleting_a_parent_task_detaches_its_subtasks(client, auth_headers, admin_headers, project_id, task_id):
    sub = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": task_id},
    )
    sub_id = sub.json["id"]

    response = client.delete(f"/api/v1/tasks/{task_id}", headers=admin_headers)
    assert response.status_code == 200

    get = client.get(f"/api/v1/tasks/{sub_id}", headers=auth_headers)
    assert get.status_code == 200
    assert get.json["parent_task_id"] is None


def test_a_non_member_learns_nothing_about_a_missing_parent_before_the_403(client, project_id, task_id):
    # Regression: parent_task_id was resolved before the team check, so a 404 or 400 for a
    # parent leaked whether it exists. An outsider must get the same 403 for any parent.
    outsider = _manager_in_other_team(client)

    response = client.post(
        "/api/v1/tasks",
        headers=outsider,
        json={"title": "Sub", "project_id": project_id, "parent_task_id": 999999},
    )
    assert response.status_code == 403


def test_a_task_created_as_done_has_completed_at(client, auth_headers, project_id):
    body = {"title": "Already finished", "status": "done", "project_id": project_id}
    response = client.post("/api/v1/tasks", headers=auth_headers, json=body)
    assert response.status_code == 201
    assert response.json["status"] == "done" and response.json["completed_at"] is not None


def test_a_task_created_open_has_no_completed_at(client, auth_headers, project_id):
    response = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "Open", "project_id": project_id})
    assert response.status_code == 201 and response.json["completed_at"] is None
