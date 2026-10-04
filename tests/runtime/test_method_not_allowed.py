"""A wrong HTTP method on a known route answers with the JSON error envelope, not Flask's HTML page."""


def test_a_wrong_method_gets_the_json_error_envelope(client):
    r = client.post("/health")
    assert r.status_code == 405
    assert r.is_json and r.get_json() == {"error": "Method not allowed"}
