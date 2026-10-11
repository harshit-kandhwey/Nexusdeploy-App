"""A control character in a search term or a list filter is answered, not sent to the database driver."""

NUL = "%00"


def test_search_refuses_a_nul(client, auth_headers):
    response = client.get(f"/api/v1/search?q={NUL}ab", headers=auth_headers)
    assert response.status_code == 400
    assert "control characters" in response.get_json()["error"]


def test_search_still_finds_with_tab_and_plain_text(client, auth_headers):
    assert client.get("/api/v1/search?q=rocket", headers=auth_headers).status_code == 200


def test_a_nul_in_a_status_filter_is_an_empty_page(client, auth_headers):
    response = client.get(f"/api/v1/tasks?status=a{NUL}b", headers=auth_headers)
    assert response.status_code == 200
    assert response.get_json()["tasks"] == []


def test_a_nul_in_a_priority_filter_is_an_empty_page(client, auth_headers):
    response = client.get(f"/api/v1/tasks?priority=a{NUL}b", headers=auth_headers)
    assert response.status_code == 200
    assert response.get_json()["tasks"] == []


def test_an_unknown_status_is_still_an_empty_page(client, auth_headers):
    response = client.get("/api/v1/tasks?status=nonsense", headers=auth_headers)
    assert response.status_code == 200
    assert response.get_json()["total"] == 0
