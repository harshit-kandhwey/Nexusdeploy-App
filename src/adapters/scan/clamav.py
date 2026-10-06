import socket
import struct

from .base import ScanBackend, ScanError, ScanResult

# clamd's INSTREAM chunk size cap is 2 MiB per the protocol; chunking below
# that keeps this working against clamd's own default StreamMaxLength.
_CHUNK_SIZE = 1024 * 1024
# A verdict line is a few dozen bytes. Anything near this size is not clamd (or is clamd misbehaving), and reading
# to EOF with no limit would let it stream unbounded data into worker memory.
MAX_REPLY_BYTES = 4096


class ClamAVScanBackend(ScanBackend):
    """Scans via clamd's INSTREAM protocol over a plain TCP socket (stdlib
    only, no client library dependency): send the file in length-prefixed
    chunks, terminate with a zero-length chunk, read clamd's verdict line."""

    def __init__(self, host, port, timeout=30):
        self._host = host
        self._port = port
        self._timeout = timeout

    def scan(self, fileobj):
        try:
            with socket.create_connection((self._host, self._port), timeout=self._timeout) as sock:
                sock.sendall(b"zINSTREAM\0")
                while True:
                    chunk = fileobj.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    sock.sendall(struct.pack("!L", len(chunk)) + chunk)
                sock.sendall(struct.pack("!L", 0))
                response = self._read_response(sock)
        except OSError as e:
            raise ScanError(str(e)) from e

        return self._parse(response)

    def _read_response(self, sock):
        chunks, received = [], 0
        while True:
            data = sock.recv(4096)
            if not data:
                break
            received += len(data)
            if received > MAX_REPLY_BYTES:
                raise ScanError(f"clamd reply is longer than {MAX_REPLY_BYTES} bytes; refusing to read more")
            chunks.append(data)
        return b"".join(chunks).rstrip(b"\0").decode("utf-8", errors="replace").strip()

    def _parse(self, response):
        # "stream: OK", "stream: <name> FOUND", "stream: <message> ERROR"
        if not response.startswith("stream:"):
            raise ScanError(f"unexpected clamd response: {response!r}")
        body = response.removeprefix("stream:").strip()
        if body == "OK":
            return ScanResult(clean=True)
        if body.endswith("FOUND"):
            signature = body.removesuffix("FOUND").strip()
            return ScanResult(clean=False, signature=signature)
        raise ScanError(f"clamd scan failed: {body}")
