"""A second request with the same Idempotency-Key while the first is still running is a 409, not a second create.

The reservation lives for a short time only, so a request that dies does not block its key for a day, and a request
that ends without a created resource (a 400, a 403, an error) releases the key so the client can fix it and retry.
"""

import json
from unittest.mock import patch

import pytest

from src import extensions
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User
from src.services import idempotency
from src.services.idempotency import IdempotencyInProgress, begin, finish, release

BODY = {"title": "T"}


@pytest.fixture(autouse=True)
def clean_keys(app):
    def wipe():
        for key in extensions.redis_client.scan_iter("idempotency:*"):
            extensions.redis_client.delete(key)

    wipe()
    yield
    wipe()


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def user_id(client, auth_headers):
    with client.application.app_context():
        return User.query.filter_by(username="testuser").first().id


def _redis_key(user_id, route, key):
    return idempotency._cache_key(user_id, route, key)


# ── the store ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_second_begin_while_the_first_is_unfinished_is_in_progress(app):
    assert begin(1, "POST /tasks", "k", BODY) == (None, None)
    with pytest.raises(IdempotencyInProgress):
        begin(1, "POST /tasks", "k", BODY)


def test_a_finished_response_is_replayed(app):
    begin(1, "POST /tasks", "k", BODY)
    finish(1, "POST /tasks", "k", BODY, 201, {"id": 5})
    assert begin(1, "POST /tasks", "k", BODY) == (201, {"id": 5})


def test_a_different_body_is_still_a_conflict_not_in_progress(app):
    begin(1, "POST /tasks", "k", BODY)
    with pytest.raises(idempotency.IdempotencyConflict):
        begin(1, "POST /tasks", "k", {"title": "other"})


def test_a_released_key_can_be_used_again(app):
    begin(1, "POST /tasks", "k", BODY)
    release(1, "POST /tasks", "k")
    assert begin(1, "POST /tasks", "k", BODY) == (None, None)


def test_release_never_removes_a_finished_response(app):
    begin(1, "POST /tasks", "k", BODY)
    finish(1, "POST /tasks", "k", BODY, 201, {"id": 5})
    release(1, "POST /tasks", "k")
    assert begin(1, "POST /tasks", "k", BODY) == (201, {"id": 5})


def test_release_does_not_remove_a_response_finished_while_it_runs(app, monkeypatch):
    """Another request finishes the key between release's read and its delete: that response must survive."""
    begin(1, "POST /tasks", "k", BODY)
    key = _redis_key(1, "POST /tasks", "k")
    real = extensions.redis_client
    finished = json.dumps({"fingerprint": idempotency._fingerprint(BODY), "status": 201, "body": {"id": 5}})
    interleaved = []

    class Interleaving:
        def get(self, name):
            raw = real.get(name)
            real.set(name, finished)  # the other request finishes right after this read
            interleaved.append(name)
            return raw

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(extensions, "redis_client", Interleaving())
    release(1, "POST /tasks", "k")
    monkeypatch.setattr(extensions, "redis_client", real)

    if interleaved:  # an implementation that reads first has just lost the finished response
        assert real.get(key) == finished.encode() or real.get(key) == finished
    assert begin(1, "POST /tasks", "k", BODY)[0] in (None, 201)


def test_release_on_a_missing_key_is_a_no_op(app):
    release(1, "POST /tasks", "never-reserved")
    assert begin(1, "POST /tasks", "never-reserved", BODY) == (None, None)


def test_a_reservation_is_short_and_a_finished_response_is_long(app):
    begin(1, "POST /tasks", "k", BODY)
    key = _redis_key(1, "POST /tasks", "k")
    reserved = extensions.redis_client.ttl(key)
    assert 0 < reserved <= idempotency.IN_PROGRESS_TTL_SECONDS

    finish(1, "POST /tasks", "k", BODY, 201, {"id": 5})
    assert extensions.redis_client.ttl(key) > idempotency.IN_PROGRESS_TTL_SECONDS


def test_release_without_redis_does_nothing(app):
    with patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client = None
        release(1, "POST /tasks", "k")


def test_release_swallows_a_redis_failure(app):
    with patch("src.services.idempotency.extensions") as mock_ext:
        mock_ext.redis_client.eval.side_effect = Exception("down")
        release(1, "POST /tasks", "k")


# ── the routes ────────────────────────────────────────────────────────────────────────────────────────


def _post_task(client, headers, key, **body):
    return client.post("/api/v1/tasks", headers={**headers, "Idempotency-Key": key}, json=body)


def test_a_task_create_while_the_same_key_is_in_flight_is_409_and_creates_nothing(
    client, auth_headers, project_id, user_id
):
    body = {"title": "T", "project_id": project_id}
    begin(user_id, "POST /tasks", "in-flight", body)  # the first request has reserved the key and is still running

    r = _post_task(client, auth_headers, "in-flight", **body)

    assert r.status_code == 409 and r.get_json() == {"error": "request in progress"}
    with client.application.app_context():
        assert Task.query.count() == 0


def test_the_retry_after_the_first_request_finishes_replays_it(client, auth_headers, project_id):
    body = {"title": "T", "project_id": project_id}
    first = _post_task(client, auth_headers, "k1", **body)
    again = _post_task(client, auth_headers, "k1", **body)
    assert first.status_code == again.status_code == 201
    assert first.get_json() == again.get_json()
    with client.application.app_context():
        assert Task.query.count() == 1


def test_a_project_create_while_the_same_key_is_in_flight_is_409(client, manager_headers, user_id):
    with client.application.app_context():
        manager = User.query.filter_by(username="manageruser").first()
        manager_id, team_id = manager.id, manager.team_id
    body = {"name": "P", "team_id": team_id}
    begin(manager_id, "POST /projects", "pk", body)

    r = client.post("/api/v1/projects", headers={**manager_headers, "Idempotency-Key": "pk"}, json=body)

    assert r.status_code == 409 and r.get_json() == {"error": "request in progress"}


def test_a_rejected_request_releases_its_key_so_a_corrected_retry_works(client, auth_headers, project_id):
    bad = _post_task(client, auth_headers, "fix-me", title="", project_id=project_id)
    assert bad.status_code == 400

    # Same key, corrected body: it used to be a 409 "different body" for a day.
    good = _post_task(client, auth_headers, "fix-me", title="Now valid", project_id=project_id)

    assert good.status_code == 201


def test_a_forbidden_request_releases_its_key(client, auth_headers, user_id):
    denied = _post_task(client, auth_headers, "k403", title="T", project_id=999999)
    assert denied.status_code == 403
    assert extensions.redis_client.get(_redis_key(user_id, "POST /tasks", "k403")) is None


def test_a_request_that_raises_releases_its_key(client, auth_headers, project_id, user_id):
    client.application.config["PROPAGATE_EXCEPTIONS"] = False
    body = {"title": "T", "project_id": project_id}
    with patch("src.api.v1.tasks.AuditLog", side_effect=RuntimeError("boom")):
        r = _post_task(client, auth_headers, "boom", **body)
    assert r.status_code == 500
    assert extensions.redis_client.get(_redis_key(user_id, "POST /tasks", "boom")) is None
    assert _post_task(client, auth_headers, "boom", **body).status_code == 201


def test_the_in_progress_answer_is_documented_in_the_api_spec(client):
    spec = json.dumps(client.get("/apispec_1.json").get_json())
    assert "still running" in spec
