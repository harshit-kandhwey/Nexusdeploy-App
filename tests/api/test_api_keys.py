"""G6: API key CRUD — create shows the plaintext once, list never does, revoke is owner-only and idempotent."""

from src.extensions import db
from src.models.api_key import ApiKey


def test_create_returns_the_plaintext_key_once(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "CI integration"})

    assert r.status_code == 201
    assert r.json["key"].startswith("ndk_")
    assert r.json["name"] == "CI integration" and r.json["scope"] == "read"
    assert "key_hash" not in r.json


def test_scope_defaults_to_read(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"})
    assert r.json["scope"] == "read"


def test_an_unknown_scope_is_400(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k", "scope": "write"})
    assert r.status_code == 400


def test_missing_name_is_400(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={})
    assert r.status_code == 400


def test_list_never_returns_the_plaintext_or_the_hash(client, auth_headers):
    client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"})

    r = client.get("/api/v1/api-keys", headers=auth_headers)

    assert r.status_code == 200 and len(r.json["api_keys"]) == 1
    assert "key" not in r.json["api_keys"][0] and "key_hash" not in r.json["api_keys"][0]


def test_list_only_shows_the_callers_own_keys(client, auth_headers, admin_headers):
    client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "dev's key"})
    client.post("/api/v1/api-keys", headers=admin_headers, json={"name": "admin's key"})

    dev_keys = client.get("/api/v1/api-keys", headers=auth_headers).json["api_keys"]
    admin_keys = client.get("/api/v1/api-keys", headers=admin_headers).json["api_keys"]

    assert [k["name"] for k in dev_keys] == ["dev's key"]
    assert [k["name"] for k in admin_keys] == ["admin's key"]


def test_revoke_is_idempotent(app, client, auth_headers):
    created = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"}).json
    key_id = created["id"]

    first = client.delete(f"/api/v1/api-keys/{key_id}", headers=auth_headers)
    second = client.delete(f"/api/v1/api-keys/{key_id}", headers=auth_headers)

    assert first.status_code == 200 and first.json["revoked_at"] is not None
    assert second.status_code == 200 and second.json["revoked_at"] == first.json["revoked_at"]

    with app.app_context():
        assert db.session.get(ApiKey, key_id).revoked_at is not None


def test_an_admin_can_revoke_anyone_elses_key(client, auth_headers, admin_headers):
    created = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "dev's key"}).json

    r = client.delete(f"/api/v1/api-keys/{created['id']}", headers=admin_headers)
    assert r.status_code == 200


def test_revoking_someone_elses_key_as_a_non_admin_is_404(client, auth_headers, manager_headers):
    created = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "dev's key"}).json

    r = client.delete(f"/api/v1/api-keys/{created['id']}", headers=manager_headers)
    assert r.status_code == 404


def test_a_revoked_key_is_never_returned_by_resolve(app, client, auth_headers):
    from src.services.api_keys import resolve_api_key

    created = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"}).json
    client.delete(f"/api/v1/api-keys/{created['id']}", headers=auth_headers)

    with app.app_context():
        assert resolve_api_key(created["key"]) is None


def _days_until(expires_at):
    from datetime import datetime, timezone

    return (datetime.fromisoformat(expires_at) - datetime.now(timezone.utc)).total_seconds() / 86400


def test_a_new_key_expires_in_90_days_by_default(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"})
    assert 89.9 < _days_until(r.json["expires_at"]) < 90.1


def test_a_key_can_ask_for_a_shorter_life(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k", "expires_in_days": 7})
    assert 6.9 < _days_until(r.json["expires_at"]) < 7.1


def test_a_life_longer_than_the_maximum_or_not_positive_is_400(client, auth_headers):
    for days in (366, 0, -1):
        r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k", "expires_in_days": days})
        assert r.status_code == 400, days


def test_a_key_made_before_a_password_change_stops_working(client, auth_headers):
    plaintext = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "k"}).json["key"]
    assert client.get("/api/v1/search?q=anything", headers={"X-Api-Key": plaintext}).status_code == 200

    me = client.get("/api/v1/auth/me", headers=auth_headers).json["id"]
    body = {"current_password": "password123", "password": "a-brand-new-pass-1"}
    assert client.put(f"/api/v1/users/{me}", headers=auth_headers, json=body).status_code == 200

    assert client.get("/api/v1/search?q=anything", headers={"X-Api-Key": plaintext}).status_code == 401


def test_the_eleventh_active_key_is_409(client, auth_headers):
    for n in range(10):
        assert client.post("/api/v1/api-keys", headers=auth_headers, json={"name": f"k{n}"}).status_code == 201

    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "one too many"})

    assert r.status_code == 409
    assert "10" in r.json["error"]


def test_revoking_a_key_frees_a_slot(client, auth_headers):
    ids = [client.post("/api/v1/api-keys", headers=auth_headers, json={"name": f"k{n}"}).json["id"] for n in range(10)]
    assert client.delete(f"/api/v1/api-keys/{ids[0]}", headers=auth_headers).status_code == 200

    assert client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "again"}).status_code == 201


def test_the_cap_is_per_user(client, auth_headers, admin_headers):
    for n in range(10):
        client.post("/api/v1/api-keys", headers=auth_headers, json={"name": f"k{n}"})

    assert client.post("/api/v1/api-keys", headers=admin_headers, json={"name": "mine"}).status_code == 201
