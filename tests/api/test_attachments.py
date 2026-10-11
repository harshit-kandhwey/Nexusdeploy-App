"""
F1: attachment upload, list, download and delete. Upload validates size and MIME type,
stores via the StorageBackend, and queues a scan (Celery) after the commit. Download is
refused unless scan_status is "clean" -- the quarantine-until-scanned rule.
"""

import io
from unittest.mock import patch

import pytest

from src.adapters.storage.base import StorageError
from src.extensions import db
from src.models.attachment import Attachment
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.utils.validation import ATTACHMENT_MAX_BYTES

DELAY = "src.tasks.scan_tasks.scan_attachment.delay"


@pytest.fixture
def world(app, client, auth_headers, admin_headers):
    """A task in testuser's team, and a second team with its own manager (outsider)."""
    with app.app_context():
        team = Team.query.first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        creator = User.query.filter_by(username="testuser").first()
        task = Task(title="T", project_id=project.id, creator_id=creator.id)
        db.session.add(task)
        db.session.commit()
        task_id = task.id

        other = Team(name="Other")
        db.session.add(other)
        db.session.commit()
        outsider = User(email="om@x.com", username="outsider", full_name="OM", team_id=other.id)
        outsider.set_password("password123")
        db.session.add(outsider)
        db.session.commit()
    login = client.post("/api/v1/auth/login", json={"username": "outsider", "password": "password123"})
    return {
        "task_id": task_id,
        "h": auth_headers,
        "admin_h": admin_headers,
        "outsider_h": {"Authorization": f'Bearer {login.json["access_token"]}'},
    }


def _upload(client, w, headers=None, filename="doc.pdf", content_type="application/pdf", content=b"%PDF-1.4 fake"):
    data = {"file": (io.BytesIO(content), filename, content_type)} if filename else {}
    return client.post(
        f"/api/v1/tasks/{w['task_id']}/attachments",
        data=data,
        headers=headers or w["h"],
        content_type="multipart/form-data",
    )


# ── upload ────────────────────────────────────────────────────────────────────


def test_upload_creates_a_pending_attachment_and_queues_the_scan(client, world):
    with patch(DELAY) as mock_delay:
        r = _upload(client, world)

    assert r.status_code == 201
    assert r.json["scan_status"] == "pending"
    assert r.json["filename"] == "doc.pdf"
    assert r.json["mime_type"] == "application/pdf"
    mock_delay.assert_called_once_with(r.json["id"])


def test_upload_rejects_a_disallowed_mime_type(client, world):
    with patch(DELAY):
        r = _upload(client, world, filename="script.exe", content_type="application/x-msdownload")

    assert r.status_code == 400
    assert "not allowed" in r.json["error"]


def test_upload_rejects_a_file_over_the_size_limit(client, world):
    with patch(DELAY):
        r = _upload(client, world, content=b"x" * (ATTACHMENT_MAX_BYTES + 1))

    assert r.status_code == 400
    assert "exceeds" in r.json["error"]


def test_upload_rejects_an_empty_file(client, world):
    with patch(DELAY):
        r = _upload(client, world, content=b"")

    assert r.status_code == 400
    assert "empty" in r.json["error"]


def test_upload_requires_a_file(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['task_id']}/attachments",
        data={},
        headers=world["h"],
        content_type="multipart/form-data",
    )

    assert r.status_code == 400
    assert "file is required" in r.json["error"]


def test_upload_is_denied_for_a_user_outside_the_task_team(client, world):
    with patch(DELAY) as mock_delay:
        r = _upload(client, world, headers=world["outsider_h"])
    mock_delay.assert_not_called()

    assert r.status_code == 404


def test_a_rejected_upload_saves_nothing(app, client, world):
    with patch(DELAY):
        _upload(client, world, filename="script.exe", content_type="application/x-msdownload")

    with app.app_context():
        assert Attachment.query.count() == 0


def test_a_broker_failure_does_not_fail_a_saved_upload(client, world):
    with patch(DELAY, side_effect=Exception("broker unreachable")):
        r = _upload(client, world)

    assert r.status_code == 201


# ── list ─────────────────────────────────────────────────────────────────────


def test_get_attachments_lists_uploaded_files(client, world):
    with patch(DELAY):
        _upload(client, world)

    r = client.get(f"/api/v1/tasks/{world['task_id']}/attachments", headers=world["h"])

    assert r.status_code == 200
    assert r.json["count"] == 1
    assert r.json["attachments"][0]["filename"] == "doc.pdf"


def test_get_attachments_is_denied_for_a_user_outside_the_task_team(client, world):
    r = client.get(f"/api/v1/tasks/{world['task_id']}/attachments", headers=world["outsider_h"])

    assert r.status_code == 404


# ── download ─────────────────────────────────────────────────────────────────


def test_download_is_refused_while_pending(client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["h"])

    assert r.status_code == 409
    assert "scan_status=pending" in r.json["error"]


def test_download_succeeds_once_clean(app, client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    with app.app_context():
        db.session.get(Attachment, attachment_id).scan_status = "clean"
        db.session.commit()

    r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["h"])

    assert r.status_code == 200
    assert r.data == b"%PDF-1.4 fake"


def test_download_is_refused_once_infected(app, client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    with app.app_context():
        db.session.get(Attachment, attachment_id).scan_status = "infected"
        db.session.commit()

    r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["h"])

    assert r.status_code == 409
    assert "scan_status=infected" in r.json["error"]


def test_download_returns_502_when_download_url_raises(app, client, world):
    """download_url can raise StorageError too (e.g. the storage circuit breaker open) even
    for a clean, existing attachment; the route must turn that into a 502 like open()'s
    StorageError already is, not let it become an unhandled 500."""
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]
    with app.app_context():
        db.session.get(Attachment, attachment_id).scan_status = "clean"
        db.session.commit()

    with patch("src.api.v1.attachments.get_storage_backend") as mock_get_backend:
        mock_get_backend.return_value.download_url.side_effect = StorageError("boom")
        r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["h"])

    assert r.status_code == 502
    assert "Could not retrieve" in r.json["error"]


def test_a_presigned_download_is_asked_for_under_the_stored_filename(app, client, world):
    """SA-10: the redirect target must make the browser download, so the route names the file to the backend."""
    with patch(DELAY):
        r = _upload(client, world, filename="Q3 report.pdf")
    attachment_id = r.json["id"]
    with app.app_context():
        db.session.get(Attachment, attachment_id).scan_status = "clean"
        db.session.commit()

    with patch("src.api.v1.attachments.get_storage_backend") as mock_get_backend:
        mock_get_backend.return_value.download_url.return_value = "https://bucket.example/obj?sig=1"
        r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["h"])

    assert r.status_code == 302 and r.headers["Location"] == "https://bucket.example/obj?sig=1"
    assert mock_get_backend.return_value.download_url.call_args.kwargs["filename"] == "Q3 report.pdf"


def test_download_is_denied_for_a_user_outside_the_task_team(app, client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]
    with app.app_context():
        db.session.get(Attachment, attachment_id).scan_status = "clean"
        db.session.commit()

    r = client.get(f"/api/v1/attachments/{attachment_id}/download", headers=world["outsider_h"])

    assert r.status_code == 404


# ── delete ───────────────────────────────────────────────────────────────────


def test_delete_removes_the_row(app, client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    r = client.delete(f"/api/v1/attachments/{attachment_id}", headers=world["admin_h"])

    assert r.status_code == 204
    with app.app_context():
        assert db.session.get(Attachment, attachment_id) is None


def test_delete_removes_the_stored_object(app, client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]
    with app.app_context():
        storage_key = db.session.get(Attachment, attachment_id).storage_key

    client.delete(f"/api/v1/attachments/{attachment_id}", headers=world["admin_h"])

    with app.app_context():
        from src.adapters.storage import get_storage_backend

        assert get_storage_backend(app).exists(storage_key) is False


def test_delete_is_forbidden_for_a_developer(client, world):
    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    r = client.delete(f"/api/v1/attachments/{attachment_id}", headers=world["h"])

    assert r.status_code == 403


def test_delete_is_denied_for_a_manager_outside_the_task_team(app, client, world):
    with app.app_context():
        team = Team.query.filter_by(name="Other").first()
        manager = User(email="mgr@x.com", username="othermgr", full_name="OM2", role="manager", team_id=team.id)
        manager.set_password("password123")
        db.session.add(manager)
        db.session.commit()
    login = client.post("/api/v1/auth/login", json={"username": "othermgr", "password": "password123"})
    mgr_headers = {"Authorization": f'Bearer {login.json["access_token"]}'}

    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    r = client.delete(f"/api/v1/attachments/{attachment_id}", headers=mgr_headers)

    assert r.status_code == 404


def test_a_failed_row_delete_leaves_the_stored_object_alone(app, client, world):
    # Regression: the storage delete used to run before the DB commit, so a failed commit left a
    # row pointing at a removed object. The object must not be touched unless the row is gone.
    from sqlalchemy.exc import OperationalError

    with patch(DELAY):
        r = _upload(client, world)
    attachment_id = r.json["id"]

    with (
        patch("src.services.storage_cleanup.get_storage_backend") as get_storage,
        patch.object(db.session, "commit", side_effect=OperationalError("commit", {}, Exception("db down"))),
    ):
        response = client.delete(f"/api/v1/attachments/{attachment_id}", headers=world["admin_h"])

    # An OperationalError other than a deadlock is an ordinary 500 (the database error handler answers it).
    assert response.status_code == 500
    get_storage.return_value.delete.assert_not_called()


# ── the client's filename ─────────────────────────────────────────────────────


def test_a_path_in_the_filename_never_reaches_the_storage_key(app, client, world):
    with patch(DELAY):
        r = _upload(client, world, filename="../../etc/pass wd.pdf")

    assert r.status_code == 201
    assert r.json["filename"] == "../../etc/pass wd.pdf"  # shown back as sent
    with app.app_context():
        key = Attachment.query.one().storage_key
    assert key.startswith(f"attachments/{world['task_id']}/") and key.count("/") == 2
    assert key.endswith("-_.._etc_pass_wd.pdf")


def test_a_nul_or_control_character_in_the_filename_is_a_400(app, client, world):
    for bad in ("a\x00b.pdf", "a\x07b.pdf"):
        assert _upload(client, world, filename=bad).status_code == 400
    with app.app_context():
        assert Attachment.query.count() == 0


def test_a_filename_over_255_characters_is_a_400(client, world):
    assert _upload(client, world, filename="n" * 252 + ".pdf").status_code == 400


def test_storage_name_keeps_only_safe_characters():
    from src.utils.validation import STORAGE_NAME_MAX, storage_name

    assert storage_name("report v2 (final).pdf") == "report_v2__final_.pdf"
    assert storage_name("../../x") == "_.._x"
    assert storage_name("...") == "file" and storage_name("") == "file"
    assert storage_name("\u0434\u043e\u043a.pdf") == "___.pdf"
    assert len(storage_name("a" * 500 + ".pdf")) == STORAGE_NAME_MAX


# ── deleting a task removes its stored objects ──────────────────────────────────


def _keys_of_two_uploads(app, client, world):
    with patch(DELAY):
        ids = [_upload(client, world, filename=f"f{n}.pdf").json["id"] for n in range(2)]
    with app.app_context():
        return [db.session.get(Attachment, i).storage_key for i in ids]


def test_deleting_a_task_removes_its_attachment_objects(app, client, world):
    from src.adapters.storage import get_storage_backend

    keys = _keys_of_two_uploads(app, client, world)
    with app.app_context():
        assert all(get_storage_backend(app).exists(k) for k in keys)

    r = client.delete(f"/api/v1/tasks/{world['task_id']}", headers=world["admin_h"])

    assert r.status_code == 200
    with app.app_context():
        assert Attachment.query.count() == 0
        assert not any(get_storage_backend(app).exists(k) for k in keys)


def test_a_storage_failure_does_not_fail_the_task_delete(app, client, world, caplog):
    from src.adapters.storage import StorageError

    keys = _keys_of_two_uploads(app, client, world)
    with patch("src.services.storage_cleanup.get_storage_backend") as backend:
        backend.return_value.delete.side_effect = StorageError("storage down")
        r = client.delete(f"/api/v1/tasks/{world['task_id']}", headers=world["admin_h"])

    assert r.status_code == 200
    assert all(k in caplog.text for k in keys) and "was not removed" in caplog.text
    with app.app_context():
        assert Task.query.count() == 0


def test_a_task_delete_that_fails_to_commit_leaves_the_objects(app, client, world):
    """The objects are removed only after the commit, so a rolled-back delete orphans nothing."""
    from src.adapters.storage import get_storage_backend

    keys = _keys_of_two_uploads(app, client, world)
    with patch("src.api.v1.tasks.db.session.commit", side_effect=RuntimeError("commit failed")):
        with pytest.raises(RuntimeError, match="commit failed"):
            client.delete(f"/api/v1/tasks/{world['task_id']}", headers=world["admin_h"])

    with app.app_context():
        assert all(get_storage_backend(app).exists(k) for k in keys)
