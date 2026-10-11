"""The generated API description says what the routes do."""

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
