"""A body of nested brackets is malformed input (400), not a RecursionError (500), on every JSON route."""

import pytest

DEEP = "[" * 100000 + "]" * 100000
JSON = {"content_type": "application/json"}


@pytest.mark.parametrize("path", ["/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/refresh-nothing"])
def test_anonymous_routes_refuse_a_deeply_nested_body(client, path):
    response = client.post(path, data=DEEP, **JSON)
    assert response.status_code in (400, 404)
    if path != "/api/v1/auth/refresh-nothing":
        assert response.status_code == 400


def test_logout_treats_it_as_no_refresh_token(client, auth_headers):
    response = client.post("/api/v1/auth/logout", data=DEEP, headers=auth_headers, **JSON)
    assert response.status_code == 200


def test_create_task_refuses_it(client, auth_headers):
    response = client.post("/api/v1/tasks", data=DEEP, headers={**auth_headers, "Idempotency-Key": "deep"}, **JSON)
    assert response.status_code == 400


def test_create_project_refuses_it(client, manager_headers):
    response = client.post(
        "/api/v1/projects", data=DEEP, headers={**manager_headers, "Idempotency-Key": "deep"}, **JSON
    )
    assert response.status_code == 400


def test_the_password_change_limiter_hook_survives_it(client, auth_headers):
    me = client.get("/api/v1/auth/me", headers=auth_headers).get_json()
    response = client.put(f"/api/v1/users/{me['id']}", data=DEEP, headers=auth_headers, **JSON)
    assert response.status_code == 400
