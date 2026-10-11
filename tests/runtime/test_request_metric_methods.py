"""The HTTP method is a metric label a client chooses: unusual methods are counted together as OTHER."""

from src.app import REQUEST_COUNT


def _methods():
    return {sample.labels["method"] for metric in REQUEST_COUNT.collect() for sample in metric.samples}


def test_an_unusual_method_does_not_add_a_series(client):
    before = _methods()
    for method in ("FOOBAR", "PROPFIND", "ABCDEFGHIJ"):
        client.open("/no-such-path", method=method)
    after = _methods()
    assert {"FOOBAR", "PROPFIND", "ABCDEFGHIJ"}.isdisjoint(after)
    assert "OTHER" in after
    assert after - before <= {"OTHER"}


def test_ordinary_methods_keep_their_own_label(client):
    client.get("/live")
    assert "GET" in _methods()
