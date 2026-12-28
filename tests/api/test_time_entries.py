"""G4: time tracking — log minutes against a task, list a task's entries and their total, correct or delete one."""

import os
import threading
import time
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.user import User


@pytest.fixture
def world(app, client):
    with app.app_context():
        team, other_team = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team, other_team])
        db.session.commit()

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team.id)
        dev.set_password("password123")
        other = User(email="other@x.com", username="other", full_name="Other", role="developer", team_id=other_team.id)
        other.set_password("password123")
        db.session.add_all([dev, other])
        db.session.commit()

        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()

        ids = {"task_id": task.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"dev": login("dev"), "other": login("other"), "ids": ids}


def test_no_time_entries_at_first(client, world):
    r = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert r.status_code == 200
    assert r.json == {"time_entries": [], "total_minutes": 0}


def test_logging_time(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries",
        headers=world["dev"],
        json={"minutes": 90, "note": "Investigated the bug"},
    )
    assert r.status_code == 201
    assert r.json["minutes"] == 90
    assert r.json["note"] == "Investigated the bug"
    assert r.json["user"]["username"] == "dev"

    listed = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert listed.json["total_minutes"] == 90
    assert len(listed.json["time_entries"]) == 1


def test_logging_time_without_a_note(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 30})
    assert r.status_code == 201
    assert r.json["note"] is None


def test_several_entries_accumulate(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 30})
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 45})

    r = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert r.json["total_minutes"] == 75
    assert len(r.json["time_entries"]) == 2

    task = client.get(f"/api/v1/tasks/{world['ids']['task_id']}", headers=world["dev"])
    assert task.json["total_minutes"] == 75


def test_minutes_must_be_at_least_one(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 0})
    assert r.status_code == 400


def test_minutes_cannot_be_negative(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": -5})
    assert r.status_code == 400


def test_minutes_cannot_exceed_the_cap(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 1441}
    )
    assert r.status_code == 400


def test_minutes_at_the_cap_is_accepted(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 1440}
    )
    assert r.status_code == 201


def test_minutes_is_required(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={})
    assert r.status_code == 400


def test_another_teams_developer_is_refused(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["other"], json={"minutes": 30}
    )
    assert r.status_code == 404

    listed = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["other"])
    assert listed.status_code == 404


def test_unknown_task_is_404(client, world):
    r = client.post("/api/v1/tasks/999999/time-entries", headers=world["dev"], json={"minutes": 30})
    assert r.status_code == 404


# ── correcting and deleting an entry ─────────────────────────────────────────


@pytest.fixture
def logged(app, client, world):
    """One entry by `dev`, plus a teammate, a manager of the team, an admin and another team's manager."""
    with app.app_context():
        team_id = User.query.filter_by(username="dev").one().team_id
        other_team_id = User.query.filter_by(username="other").one().team_id
        for name, role, team in (
            ("peer", "developer", team_id),
            ("boss", "manager", team_id),
            ("root", "admin", None),
            ("rival", "manager", other_team_id),
        ):
            user = User(email=f"{name}@x.com", username=name, full_name=name, role=role, team_id=team)
            user.set_password("password123")
            db.session.add(user)
        db.session.commit()
        ids = {u.username: u.id for u in User.query.all()}

    headers = {"dev": world["dev"], "other": world["other"]}
    for name in ("peer", "boss", "root", "rival"):
        r = client.post("/api/v1/auth/login", json={"username": name, "password": "password123"})
        headers[name] = {"Authorization": f"Bearer {r.json['access_token']}"}

    task_id = world["ids"]["task_id"]
    r = client.post(
        f"/api/v1/tasks/{task_id}/time-entries", headers=world["dev"], json={"minutes": 30, "note": "first"}
    )
    url = f"/api/v1/time-entries/{r.json['id']}"
    return {"h": headers, "ids": ids, "task_id": task_id, "entry": r.json, "url": url}


def _audit(app, entry_id, action):
    with app.app_context():
        rows = AuditLog.query.filter_by(entity_type="time_entry", entity_id=entry_id, action=action)
        return [(r.user_id, r.changes) for r in rows.order_by(AuditLog.id)]


def _stored(app, entry_id):
    with app.app_context():
        entry = db.session.get(TimeEntry, entry_id)
        return None if entry is None else (entry.minutes, entry.note)


def _total(client, logged):
    return client.get(f"/api/v1/tasks/{logged['task_id']}", headers=logged["h"]["root"]).json["total_minutes"]


@pytest.mark.parametrize("who", ["dev", "boss", "root"])
def test_the_author_a_manager_and_an_admin_can_correct_an_entry(app, client, logged, who):
    r = client.put(logged["url"], headers=logged["h"][who], json={"minutes": 45, "note": "corrected"})

    assert r.status_code == 200, r.json
    assert (r.json["minutes"], r.json["note"]) == (45, "corrected")
    assert r.json["user"]["username"] == "dev"  # the entry stays the author's, whoever corrected it
    assert _total(client, logged) == 45
    assert _audit(app, logged["entry"]["id"], "updated") == [
        (
            logged["ids"][who],
            {
                "task_id": logged["task_id"],
                "user_id": logged["ids"]["dev"],
                "minutes": {"old": 30, "new": 45},
                "note": {"old": "first", "new": "corrected"},
            },
        )
    ]


@pytest.mark.parametrize("who", ["dev", "boss", "root"])
def test_the_author_a_manager_and_an_admin_can_delete_an_entry(app, client, logged, who):
    r = client.delete(logged["url"], headers=logged["h"][who])

    assert r.status_code == 204 and r.data == b""
    assert _stored(app, logged["entry"]["id"]) is None
    assert _total(client, logged) == 0
    listed = client.get(f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"]["dev"])
    assert listed.json == {"time_entries": [], "total_minutes": 0}
    assert _audit(app, logged["entry"]["id"], "deleted") == [
        (
            logged["ids"][who],
            {"task_id": logged["task_id"], "user_id": logged["ids"]["dev"], "minutes": 30, "note": "first"},
        )
    ]


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("who, status", [("peer", 403), ("other", 404), ("rival", 404)])
def test_nobody_else_can_change_an_entry(app, client, logged, method, who, status):
    r = client.open(logged["url"], method=method, headers=logged["h"][who], json={"minutes": 1})

    assert r.status_code == status, r.json
    assert _stored(app, logged["entry"]["id"]) == (30, "first")
    assert _audit(app, logged["entry"]["id"], "updated") == _audit(app, logged["entry"]["id"], "deleted") == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("new_team", ["another", None])
def test_an_author_who_lost_access_to_the_task_cannot_change_their_entry(app, client, logged, method, new_team):
    with app.app_context():
        team_id = User.query.filter_by(username="other").one().team_id if new_team else None
        User.query.filter_by(username="dev").one().team_id = team_id
        db.session.commit()

    r = client.open(logged["url"], method=method, headers=logged["h"]["dev"], json={"minutes": 1})

    assert r.status_code == 404 and r.json == {"error": "Not found"}
    assert _stored(app, logged["entry"]["id"]) == (30, "first")


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_a_missing_entry_is_404(client, logged, method):
    r = client.open("/api/v1/time-entries/999999", method=method, headers=logged["h"]["root"], json={"minutes": 1})
    assert r.status_code == 404


def test_only_the_fields_sent_are_changed_and_audited(app, client, logged):
    r = client.put(logged["url"], headers=logged["h"]["dev"], json={"minutes": 1440})
    assert r.status_code == 200 and (r.json["minutes"], r.json["note"]) == (1440, "first")

    r = client.put(logged["url"], headers=logged["h"]["dev"], json={"note": None})
    assert r.status_code == 200 and (r.json["minutes"], r.json["note"]) == (1440, None)

    rows = [changes for _, changes in _audit(app, logged["entry"]["id"], "updated")]
    assert [sorted(set(c) - {"task_id", "user_id"}) for c in rows] == [["minutes"], ["note"]]
    assert rows[1]["note"] == {"old": "first", "new": None}


@pytest.mark.parametrize("body", [{}, {"minutes": 30, "note": "first"}, {"task_id": 999999, "user_id": 999999}])
def test_an_update_that_changes_nothing_writes_no_audit_row(app, client, logged, body):
    r = client.put(logged["url"], headers=logged["h"]["dev"], json=body)

    assert r.status_code == 200
    assert (r.json["task_id"], r.json["user"]["id"]) == (logged["task_id"], logged["ids"]["dev"])
    assert _audit(app, logged["entry"]["id"], "updated") == []


@pytest.mark.parametrize(
    "body",
    [
        {"minutes": 0},
        {"minutes": 1441},
        {"minutes": None},
        {"minutes": "ten"},
        {"note": "x" * 501},
        {"note": 5},
        {"minutes": 45, "note": "x" * 501},  # one bad field: nothing is applied
        [],
    ],
)
def test_a_bad_correction_is_400_and_changes_nothing(app, client, logged, body):
    r = client.put(logged["url"], headers=logged["h"]["dev"], json=body)

    assert r.status_code == 400, r.json
    assert _stored(app, logged["entry"]["id"]) == (30, "first")
    assert _audit(app, logged["entry"]["id"], "updated") == []


def test_the_export_shows_entries_as_they_now_are(client, logged):
    url = f"/api/v1/users/{logged['ids']['dev']}/export"
    client.put(logged["url"], headers=logged["h"]["boss"], json={"minutes": 5})
    assert [e["minutes"] for e in client.get(url, headers=logged["h"]["dev"]).json["time_entries"]] == [5]

    client.delete(logged["url"], headers=logged["h"]["boss"])
    assert client.get(url, headers=logged["h"]["dev"]).json["time_entries"] == []


def _erase(client, logged):
    r = client.post(f"/api/v1/users/{logged['ids']['dev']}/erase", headers=logged["h"]["root"])
    assert r.status_code == 200, r.json


def _audited_notes(app, entry_id):
    return [changes.get("note") for action in ("updated", "deleted") for _, changes in _audit(app, entry_id, action)]


REMOVED = {"removed": True}


def test_erasing_the_author_removes_their_notes_from_the_trail_and_keeps_the_entry(app, client, logged):
    entry_id = logged["entry"]["id"]
    client.put(logged["url"], headers=logged["h"]["boss"], json={"note": "second"})
    second = client.post(
        f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"]["dev"], json={"minutes": 5, "note": "x"}
    ).json["id"]
    client.delete(f"/api/v1/time-entries/{second}", headers=logged["h"]["dev"])

    _erase(client, logged)

    assert _audited_notes(app, entry_id) == [REMOVED]
    assert _audited_notes(app, second) == [REMOVED]
    assert _stored(app, entry_id) == (30, "second")  # content stays, like comments and tasks
    ((_, changes),) = _audit(app, entry_id, "updated")
    assert changes["user_id"] == logged["ids"]["dev"]  # the rest of the row is untouched


def test_erasing_leaves_other_authors_notes_in_the_trail(app, client, logged):
    theirs = client.post(
        f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"]["peer"], json={"minutes": 5, "note": "p"}
    ).json["id"]
    client.delete(f"/api/v1/time-entries/{theirs}", headers=logged["h"]["peer"])

    _erase(client, logged)

    assert _audited_notes(app, theirs) == ["p"]


@pytest.mark.parametrize("method", ["put", "delete"])
def test_changing_an_erased_authors_entry_records_no_note_text(app, client, logged, method):
    _erase(client, logged)
    body = {"note": "after"} if method == "put" else None

    r = getattr(client, method)(logged["url"], headers=logged["h"]["boss"], json=body)

    assert r.status_code in (200, 204), r.json
    assert _audited_notes(app, logged["entry"]["id"]) == [REMOVED]


def _race(app, logged, second_method):
    """
    A correction to 45 minutes, and `second_method` sent while the first still holds its transaction open
    (slowed just after it has read the old values). Returns both statuses, the first one's first.
    """
    from src.api.v1 import time_entries as module

    real_values = module._audited_values
    reading = threading.Event()

    def slow_values(entry):
        values = real_values(entry)
        if not reading.is_set():
            reading.set()
            time.sleep(0.6)
        return values

    results = {}

    def send(name, method, body):
        with app.test_client() as own_client:
            response = own_client.open(logged["url"], method=method, headers=logged["h"]["dev"], json=body)
            results[name] = response.status_code

    with patch.object(module, "_audited_values", slow_values):
        first = threading.Thread(target=send, args=("first", "PUT", {"minutes": 45}))
        first.start()
        assert reading.wait(timeout=30)
        send("second", second_method, {"minutes": 60})
        first.join(timeout=30)
    return results["first"], results["second"]


needs_row_locks = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="row locks need PostgreSQL"
)


@needs_row_locks
def test_concurrent_corrections_audit_an_unbroken_chain_of_old_values(app, logged):
    assert _race(app, logged, "PUT") == (200, 200)

    minutes = [changes["minutes"] for _, changes in _audit(app, logged["entry"]["id"], "updated")]
    assert minutes == [{"old": 30, "new": 45}, {"old": 45, "new": 60}]
    assert _stored(app, logged["entry"]["id"]) == (60, "first")


@needs_row_locks
def test_a_delete_during_a_correction_waits_and_audits_the_corrected_value(app, logged):
    assert _race(app, logged, "DELETE") == (200, 204)

    assert [c["minutes"] for _, c in _audit(app, logged["entry"]["id"], "deleted")] == [45]
    assert _stored(app, logged["entry"]["id"]) is None


# ── ETag / If-Match ──────────────────────────────────────────────────────────


def _listed_etag(client, logged, who="dev"):
    r = client.get(f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"][who])
    return {e["id"]: e["etag"] for e in r.json["time_entries"]}[logged["entry"]["id"]]


def _change(client, logged, method, if_match, who="dev", body=None):
    headers = {**logged["h"][who], "If-Match": if_match}
    return client.open(logged["url"], method=method, headers=headers, json=body or {"minutes": 45})


def test_create_list_and_update_hand_out_the_same_etag(client, logged):
    created = client.post(
        f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"]["dev"], json={"minutes": 5}
    )
    listed = client.get(f"/api/v1/tasks/{logged['task_id']}/time-entries", headers=logged["h"]["dev"])
    etags = {e["id"]: e["etag"] for e in listed.json["time_entries"]}

    assert created.headers["ETag"].startswith('"') and created.headers["ETag"] == etags[created.json["id"]]
    assert len(set(etags.values())) == 2

    updated = client.put(logged["url"], headers=logged["h"]["dev"], json={"minutes": 45})
    assert updated.headers["ETag"] == _listed_etag(client, logged) != etags[logged["entry"]["id"]]


@pytest.mark.parametrize("method, status", [("PUT", 200), ("DELETE", 204)])
@pytest.mark.parametrize("form", ["current", "star", "list"])
def test_a_matching_if_match_lets_the_change_through(client, logged, method, status, form):
    etag = _listed_etag(client, logged)
    if_match = {"current": etag, "star": "*", "list": f'"other", {etag}'}[form]

    assert _change(client, logged, method, if_match).status_code == status


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("correction", [{"minutes": 31}, {"note": "second"}, {"note": None}])
def test_a_stale_if_match_is_412_and_changes_nothing(app, client, logged, method, correction):
    stale = _listed_etag(client, logged)
    client.put(logged["url"], headers=logged["h"]["boss"], json=correction)
    before = _stored(app, logged["entry"]["id"])

    r = _change(client, logged, method, stale)

    assert r.status_code == 412 and "error" in r.json
    assert _stored(app, logged["entry"]["id"]) == before
    assert len(_audit(app, logged["entry"]["id"], "updated")) == 1
    assert _audit(app, logged["entry"]["id"], "deleted") == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("form", ["weak", "empty"])
def test_a_weak_or_empty_if_match_is_412(app, client, logged, method, form):
    if_match = {"weak": "W/" + _listed_etag(client, logged), "empty": ""}[form]

    assert _change(client, logged, method, if_match).status_code == 412
    assert _stored(app, logged["entry"]["id"]) == (30, "first")


def test_no_note_and_the_note_none_have_different_etags(client, logged):
    cleared = client.put(logged["url"], headers=logged["h"]["dev"], json={"note": None}).headers["ETag"]
    worded = client.put(logged["url"], headers=logged["h"]["dev"], json={"note": "None"}).headers["ETag"]

    assert cleared != worded


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("who, status", [("peer", 403), ("other", 404), ("rival", 404)])
def test_if_match_tells_nothing_to_someone_who_may_not_change_the_entry(client, logged, method, who, status):
    assert _change(client, logged, method, '"stale"', who=who).status_code == status


@needs_row_locks
@pytest.mark.parametrize("second_method", ["PUT", "DELETE"])
def test_two_concurrent_changes_with_one_etag_one_wins_and_the_other_is_412(app, client, logged, second_method):
    """
    The entry is locked before If-Match is compared. The check is slowed, so the first request's transaction is
    still open when the second arrives: without the lock the second passes the same check.
    """
    from src.api.v1 import time_entries as module

    real_check = module.if_match_mismatch
    checking = threading.Event()

    def slow_check(*args, **kwargs):
        result = real_check(*args, **kwargs)
        if not checking.is_set():
            checking.set()
            time.sleep(0.6)
        return result

    etag = _listed_etag(client, logged)
    results = {}

    def send(name, method, minutes):
        with app.test_client() as own_client:
            results[name] = _change(own_client, logged, method, etag, body={"minutes": minutes}).status_code

    with patch.object(module, "if_match_mismatch", slow_check):
        first = threading.Thread(target=send, args=("first", "PUT", 45))
        first.start()
        assert checking.wait(timeout=30)
        send("second", second_method, 60)
        first.join(timeout=30)

    assert (results["first"], results["second"]) == (200, 412), results
    assert _stored(app, logged["entry"]["id"]) == (45, "first")
