"""A plain-http webhook may name a private or loopback host, never a link-local one (the cloud metadata address)."""

import pytest

from src.utils.network import plain_http_allowed


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.0.1/hook",
        "http://[fe80::1]/hook",
    ],
)
def test_a_link_local_address_is_not_allowed_over_plain_http(url):
    assert plain_http_allowed(url) is False


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/hook",
        "http://127.0.0.1:8080/hook",
        "http://[::1]/hook",
        "http://10.1.2.3/hook",
        "http://192.168.0.5/hook",
        "http://172.16.0.9/hook",
    ],
)
def test_loopback_and_private_addresses_are_still_allowed_over_plain_http(url):
    assert plain_http_allowed(url) is True


def test_a_public_address_and_a_name_still_need_https():
    assert plain_http_allowed("http://8.8.8.8/hook") is False
    assert plain_http_allowed("http://hooks.example.com/hook") is False
