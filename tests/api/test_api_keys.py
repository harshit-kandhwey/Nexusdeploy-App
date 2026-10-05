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
