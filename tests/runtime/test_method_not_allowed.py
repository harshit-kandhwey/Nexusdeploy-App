"""A wrong HTTP method on a known route answers with the JSON error envelope, not Flask's HTML page, and names the
methods the route does allow (RFC 9110 requires the Allow header)."""

import pytest


def test_a_wrong_method_gets_the_json_error_envelope(client):
    r = client.post("/health")
    assert r.status_code == 405
    assert r.is_json and r.get_json() == {"error": "Method not allowed"}


@pytest.mark.parametrize("path", ["/health", "/live"])
def test_a_405_carries_the_allow_header(client, path):
    r = client.post(path)
    assert r.status_code == 405
    assert set(r.headers["Allow"].replace(" ", "").split(",")) == {"GET", "HEAD", "OPTIONS"}


def test_a_405_on_an_api_route_lists_its_methods(client, auth_headers):
    r = client.delete("/api/v1/auth/login", headers=auth_headers)
    assert r.status_code == 405
    assert "POST" in r.headers["Allow"]
