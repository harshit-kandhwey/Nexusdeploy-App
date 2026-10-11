"""SA-10: an S3 download link forces a download under the stored name, so a PDF or an image does not render on the
storage origin. The header is built from the client's own file name, so it must hold no line break, no stray quote
and no byte outside what RFC 6266 allows."""

import io
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

import pytest

from src.adapters.storage.base import attachment_content_disposition
from src.adapters.storage.local import LocalStorageBackend
from src.adapters.storage.s3 import S3StorageBackend


def _backend():
    with patch("src.adapters.storage.s3.boto3") as boto3:
        boto3.client.return_value = MagicMock()
        backend = S3StorageBackend(bucket="b", region="us-east-1")
    return backend, backend._client


def _params(client):
    return client.generate_presigned_url.call_args.kwargs["Params"]


def test_a_named_download_is_presigned_as_an_attachment():
    backend, client = _backend()

    backend.download_url("k", filename="report.pdf")

    params = _params(client)
    assert params["Bucket"] == "b" and params["Key"] == "k"
    assert params["ResponseContentDisposition"].startswith("attachment;")
    assert "filename*=UTF-8''report.pdf" in params["ResponseContentDisposition"]


def test_without_a_name_the_link_is_unchanged():
    backend, client = _backend()

    backend.download_url("k")

    assert _params(client) == {"Bucket": "b", "Key": "k"}
    assert client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 300


def test_the_lifetime_and_the_name_combine():
    backend, client = _backend()

    backend.download_url("k", expires_in=60, filename="a.txt")

    assert client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 60
    assert "ResponseContentDisposition" in _params(client)


def test_the_local_backend_accepts_and_ignores_a_name(tmp_path):
    backend = LocalStorageBackend(str(tmp_path))
    backend.upload("docs/a.txt", io.BytesIO(b"x"))

    assert backend.download_url("docs/a.txt", filename="a.txt") is None
    assert backend.download_url("docs/a.txt", expires_in=10, filename="a.txt") is None


@pytest.mark.parametrize(
    "name",
    [
        "evil\r\nSet-Cookie: x=1.pdf",
        'quote".pdf',
        "back\\slash.pdf",
        "nul\x00.pdf",
        "tab\t.pdf",
        "ünïcödé 日本語.pdf",
        "percent%20.pdf",
        "../../etc/passwd",
        "",
    ],
)
def test_the_header_holds_only_safe_characters(name):
    header = attachment_content_disposition(name)

    assert header.startswith("attachment; filename=")
    assert all(0x20 <= ord(c) < 0x7F for c in header)  # ASCII, printable: no CR, LF or NUL
    fallback = header.split('filename="', 1)[1].split('"', 1)[0]
    assert '"' not in fallback and "\\" not in fallback and "%" not in fallback and "/" not in fallback


def test_a_unicode_name_is_percent_encoded_in_the_extended_parameter():
    header = attachment_content_disposition("réport 日本.pdf")

    extended = header.split("filename*=UTF-8''", 1)[1]
    assert unquote(extended) == "réport 日本.pdf"
    assert " " not in extended


def test_a_line_break_cannot_start_a_second_header():
    header = attachment_content_disposition("a\r\nX-Injected: yes")

    assert "\r" not in header and "\n" not in header
    assert "X-Injected" in header  # kept as inert text inside the quoted name, not as a header line
    assert unquote(header.split("filename*=UTF-8''", 1)[1]) == "aX-Injected: yes"


def test_an_empty_name_still_gets_a_usable_one():
    assert 'filename="download"' in attachment_content_disposition("")
