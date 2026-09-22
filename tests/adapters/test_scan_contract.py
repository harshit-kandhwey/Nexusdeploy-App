"""Shared behaviour every ScanBackend implementation must satisfy. Runs
against NoOpScanBackend always, and against ClamAVScanBackend when
CLAMAV_TEST_HOST points at a reachable clamd (in CI; unset and skipped in an
ordinary local run)."""

import io
import os
import socket

import pytest

from src.adapters.scan.base import ScanError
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
