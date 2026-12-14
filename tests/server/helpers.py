"""Stream and render stand-ins shared by server tests."""

import json
from unittest.mock import AsyncMock, MagicMock


def _echo_stream(response_fields: dict, stale_first: dict | None = None):
    """Mock reader/writer pair that answers each written request with a matching id."""
    sent: list[dict] = []
    mock_writer = AsyncMock()
    mock_writer.write = MagicMock(side_effect=lambda data: sent.append(json.loads(data)))
    mock_writer.drain = AsyncMock()
    mock_writer.close = MagicMock()
    mock_writer.sent = sent
    lines: list[bytes] = []

    async def readline():
        if not lines:
            if stale_first is not None:
                lines.append(json.dumps(stale_first).encode() + b"\n")
            lines.append(json.dumps({"id": sent[-1]["id"], **response_fields}).encode() + b"\n")
        return lines.pop(0)

    mock_reader = AsyncMock()
    mock_reader.readline = readline
    mock_reader.at_eof = MagicMock(return_value=False)
    return mock_reader, mock_writer


class _FakeRender:
    resolution_x = 1920
    resolution_y = 1080
    filepath = ""

    def __init__(self, engines):
        self._engines = engines
        self._engine = engines[0]

    @property
    def engine(self):
        return self._engine

    @engine.setter
    def engine(self, value):
        if value not in self._engines:
            raise TypeError(f'enum "{value}" not found in {self._engines}')
        self._engine = value


def png_bytes(width: int = 4, height: int = 4, rgb: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    """A small valid PNG, written with the standard library."""
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    row = b"\x00" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def hdr_bytes(width: int = 4, height: int = 2) -> bytes:
    """A small valid Radiance HDR (uncompressed RGBE scanlines)."""
    return (
        b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n"
        + f"-Y {height} +X {width}\n".encode()
        + bytes([128, 128, 128, 129]) * (width * height)
    )


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str], body: bytes):
        self.status, self.headers, self._body, self.closed = status, headers, body, False

    def read(self, size: int) -> bytes:
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeWeb:
    """A stand-in for the HTTPS transport: URL -> body, redirect or status. Records every request."""

    def __init__(self, routes: dict | None = None):
        self.routes = dict(routes or {})
        self.requests: list[str] = []
        self.responses: list[FakeResponse] = []

    def __call__(self, url: str, timeout: float) -> FakeResponse:
        self.requests.append(url)
        target = self.routes.get(url)
        if target is None:
            response = FakeResponse(404, {}, b"")
        elif isinstance(target, bytes):
            response = FakeResponse(200, {"content-length": str(len(target))}, target)
        elif isinstance(target, (dict, list)):
            body = json.dumps(target).encode()
            response = FakeResponse(200, {"content-length": str(len(body))}, body)
        elif isinstance(target, tuple) and target[0] == "redirect":
            response = FakeResponse(302, {"location": target[1]}, b"")
        elif isinstance(target, tuple) and target[0] == "unsized":  # no Content-Length: only the stream tells the size
            response = FakeResponse(200, {}, target[1])
        elif isinstance(target, tuple) and target[0] == "status":
            response = FakeResponse(target[1], {}, b"")
        else:
            raise target  # an exception to raise, such as a timeout
        self.responses.append(response)
        return response
