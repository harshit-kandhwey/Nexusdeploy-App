"""Shared behaviour every ScanBackend implementation must satisfy. Runs
against NoOpScanBackend always, and against ClamAVScanBackend when
CLAMAV_TEST_HOST points at a reachable clamd (in CI; unset and skipped in an
ordinary local run)."""

import io
import os
import socket
import threading

import pytest

from src.adapters.scan.base import ScanError
from src.adapters.scan.clamav import ClamAVScanBackend
from src.adapters.scan.noop import NoOpScanBackend

# The EICAR test string: a harmless byte sequence every antivirus engine is
# designed to flag as a "virus", specifically so it's safe to use in tests.
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def _clamav_backend():
    host = os.environ.get("CLAMAV_TEST_HOST")
    if not host:
        pytest.skip("CLAMAV_TEST_HOST not set; no clamd to test against")

    port = int(os.environ.get("CLAMAV_TEST_PORT", "3310"))
    try:
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError as e:
        pytest.skip(f"cannot reach {host}:{port}: {e}")

    from src.adapters.scan.clamav import ClamAVScanBackend

    return ClamAVScanBackend(host=host, port=port)


@pytest.fixture(params=["noop", "clamav"])
def backend(request):
    if request.param == "noop":
        return NoOpScanBackend()
    return _clamav_backend()


def test_a_harmless_file_is_clean(backend):
    result = backend.scan(io.BytesIO(b"just some ordinary file content"))

    assert result.clean is True


# ── clamav-only: NoOpScanBackend has no way to report "infected" by design ──


def test_clamav_flags_the_eicar_test_file():
    backend = _clamav_backend()

    result = backend.scan(io.BytesIO(EICAR))

    assert result.clean is False
    assert result.signature


def test_clamav_raises_on_an_unreachable_host():
    from src.adapters.scan.clamav import ClamAVScanBackend

    backend = ClamAVScanBackend(host="localhost", port=1, timeout=1)

    with pytest.raises(ScanError):
        backend.scan(io.BytesIO(b"x"))


# ── clamd's reply is capped ──────────────────────────────────────────────────


def _fake_clamd(reply):
    """A one-shot TCP server that reads an INSTREAM request through its terminating zero chunk, then sends `reply`."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        with conn:
            seen = b""
            while not seen.endswith(b"\x00\x00\x00\x00"):
                data = conn.recv(65536)
                if not data:
                    break
                seen += data
            conn.sendall(reply)
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


def _scan(reply):
    return ClamAVScanBackend("127.0.0.1", _fake_clamd(reply), timeout=5).scan(io.BytesIO(b"hello"))


def test_a_normal_clamd_reply_is_parsed():
    assert _scan(b"stream: OK\x00").clean is True
    found = _scan(b"stream: Eicar-Test-Signature FOUND\x00")
    assert found.clean is False and found.signature == "Eicar-Test-Signature"


def test_an_oversize_clamd_reply_is_refused_not_buffered():
    with pytest.raises(ScanError, match="longer than 4096 bytes"):
        _scan(b"stream: " + b"A" * 20000 + b" FOUND\x00")


def test_a_reply_just_under_the_cap_is_still_read():
    # Long, but within the cap: it is parsed, then reported as the scan error it says it is.
    with pytest.raises(ScanError, match="clamd scan failed"):
        _scan(b"stream: " + b"B" * 3000 + b" ERROR\x00")
