"""The generated API description says what the routes do."""

import re

import pytest

from src.utils.etag import compute_etag


def _responses(client, path, method):
    spec = client.get("/apispec_1.json").get_json()
    return spec["paths"][path][method]["responses"]


def test_export_and_erase_document_404_for_someone_elses_user_not_403(client):
    # Another user's id answers 404, the same as an id that does not exist (a673764); nobody learns which ids exist.
    for path, method in (("/api/v1/users/{user_id}/export", "get"), ("/api/v1/users/{user_id}/erase", "post")):
        responses = _responses(client, path, method)
        assert "404" in responses and "403" not in responses, (path, sorted(responses))


def test_the_etag_is_documented_as_strong():
    assert "strong" in compute_etag.__doc__ and "weak" not in compute_etag.__doc__.lower()


def test_every_api_route_is_in_the_spec(app, client):
    # A route without a "---" docstring is missing from the spec, so the contract fuzzer never calls it.
    paths = client.get("/apispec_1.json").get_json()["paths"]
    missing = [
        f"{method} {rule.rule}"
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith("/api/v1/")
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"})
        if method.lower() not in paths.get(re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", r"{\1}", rule.rule), {})
    ]
    assert missing == []


def _api_operations(app, client):
    """(method, url with every id set to 999999, the spec entry) for each /api/v1 route."""
    paths = client.get("/apispec_1.json").get_json()["paths"]
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/api/v1/"):
            continue
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            spec_path = re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", r"{\1}", rule.rule)
            yield method, re.sub(r"<[^<>]+>", "999999", rule.rule), paths[spec_path][method.lower()]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-token"}], ids=["no token", "bad token"])
def test_the_answer_to_a_missing_or_bad_token_is_documented(app, client, headers):
    undocumented = []
    for method, url, operation in _api_operations(app, client):
        status = client.open(url, method=method, headers=headers).status_code
        if status in (401, 422) and str(status) not in operation["responses"]:
            undocumented.append(f"{status} {method} {url}")
    assert undocumented == []


def test_every_route_with_an_id_documents_404(app, client):
    missing = [
        f"{method} {url}"
        for method, url, operation in _api_operations(app, client)
        if "999999" in url and "404" not in operation["responses"]
    ]
    assert missing == []
