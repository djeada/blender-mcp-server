"""Guarded HTTPS access for asset acquisition.

Nothing here connects unless the policy opted in. A request must use https, name a host on the allowlist, stay
on allowlisted hosts through every redirect, and finish inside the time and size budgets. Downloads are written to
a temporary file, hashed while they stream and moved into place only when they verify.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import ssl
import time
import urllib.parse
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from blender_mcp_server.shared import policy

USER_AGENT = "blender-mcp-server"  # generic: providers ask clients to identify themselves, and nothing more
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
CHUNK = 64 * 1024
REDIRECTS = (301, 302, 303, 307, 308)
_SECRET_QUERY = re.compile(r"(?i)([?&;]\w*(?:key|token|secret|sig|signature|auth|password|credential)\w*=)[^&\s#]*")
_SECRET_HEADER = re.compile(r"(?i)((?:authorization|cookie|x-api-key)\s*[:=]\s*)(?:bearer\s+|basic\s+)?\S+")


def label(url: str) -> str:
    """A URL as it may appear in a message or log: no credentials, query or fragment."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    return f"{parts.scheme}://{host}{parts.path}" if parts.scheme else url.split("?", 1)[0].split("#", 1)[0]


def redact(text: str) -> str:
    """Remove anything shaped like a credential from text that is about to be shown or logged."""
    text = _SECRET_QUERY.sub(r"\1***", text)
    text = _SECRET_HEADER.sub(r"\1***", text)
    return re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", "Bearer ***", text)


class Response(Protocol):
    status: int
    headers: dict[str, str]  # keys in lower case

    def read(self, size: int) -> bytes: ...

    def close(self) -> None: ...


Transport = Callable[[str, float], Response]


class _Http:
    def __init__(self, connection: http.client.HTTPSConnection, response: http.client.HTTPResponse):
        self._connection, self._response = connection, response
        self.status = response.status
        self.headers = {key.lower(): value for key, value in response.getheaders()}

    def read(self, size: int) -> bytes:
        return self._response.read(size)

    def close(self) -> None:
        self._connection.close()


def https_transport(url: str, timeout: float) -> Response:
    """One GET over verified TLS. Redirects are followed by the caller, which checks each hop."""
    parts = urllib.parse.urlsplit(url)
    connection = http.client.HTTPSConnection(
        parts.hostname or "", parts.port or 443, timeout=timeout, context=ssl.create_default_context()
    )
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        # No credentials, cookies or referrer are ever sent, and compression stays off so sizes mean what they say.
        connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        return _Http(connection, connection.getresponse())
    except BaseException:
        connection.close()
        raise


TRANSPORT: Transport = https_transport  # tests replace this; nothing else should


def _failure(message: str, *, retryable: bool = True) -> protocol.BridgeError:
    return protocol.BridgeError("command_failed", redact(message), retryable=retryable)


class Fetcher:
    """Downloads for one request, bound to the policy's switches and limits."""

    def __init__(self, configured: policy.Policy, provider_hosts: Iterable[str] = ()):
        self.allowed = configured.allow_network
        self.timeout = float(configured.download_timeout)
        self.budget = int(configured.max_download_bytes)
        self.hosts = {host.lower() for host in provider_hosts} | set(configured.network_hosts)

    def check(self, url: str) -> None:
        if not self.allowed:
            raise PermissionError(
                "Network access is off. Set allow_network in the policy file (or BLENDER_MCP_ALLOW_NETWORK=1 "
                "when there is none) to search or download assets"
            )
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https":
            raise protocol.InvalidArgumentsError(f"Only https downloads are allowed, not {label(url)}")
        if parts.username or parts.password or parts.port not in (None, 443):
            raise protocol.InvalidArgumentsError("Download URLs may not carry credentials or a custom port")
        host = (parts.hostname or "").lower()
        if host not in self.hosts:
            raise PermissionError(
                f"Host '{host}' is not allowed. Providers use {', '.join(sorted(self.hosts)) or 'no hosts'}; "
                "add a host to network_hosts in the policy to permit another"
            )

    def _open(self, url: str) -> Response:
        for _ in range(MAX_REDIRECTS + 1):
            self.check(url)
            try:
                response = TRANSPORT(url, self.timeout)
            except (OSError, http.client.HTTPException) as exc:
                raise _failure(f"Could not reach {label(url)}: {type(exc).__name__}") from None
            if response.status in REDIRECTS:
                location = response.headers.get("location")
                response.close()
                if not location:
                    raise _failure(f"{label(url)} redirected without a location", retryable=False)
                url = urllib.parse.urljoin(url, location)  # checked again at the top of the loop
                continue
            if response.status != 200:
                response.close()
                raise _failure(f"{label(url)} answered HTTP {response.status}", retryable=response.status >= 500)
            return response
        raise _failure(f"{label(url)} redirected more than {MAX_REDIRECTS} times", retryable=False)

    def get_json(self, url: str, limit: int = MAX_JSON_BYTES) -> Any:
        response = self._open(url)
        try:
            body = _read_all(response, limit, time.monotonic() + self.timeout * 3, url)
        finally:
            response.close()
        try:
            return json.loads(body)
        except ValueError:
            raise _failure(f"{label(url)} did not answer with JSON", retryable=False) from None

    def download(
        self,
        url: str,
        target: Path,
        *,
        limit: int,
        size: int | None = None,
        md5: str | None = None,
        sha256: str | None = None,
    ) -> dict[str, Any]:
        """Stream a file to `target`, which only appears once its size and hashes verify."""
        response = self._open(url)
        staged = target.with_name(f".{uuid.uuid4().hex}.partial")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > limit:
                raise protocol.BridgeError(
                    "budget_exceeded", f"{label(url)} is {int(declared)} bytes; the budget is {limit}"
                )
            hashes = {"md5": hashlib.md5(usedforsecurity=False), "sha256": hashlib.sha256()}  # noqa: S324
            total, deadline = 0, time.monotonic() + max(self.timeout * 10, 60)
            with staged.open("wb") as out:
                while chunk := response.read(CHUNK):
                    total += len(chunk)
                    if total > limit:
                        raise protocol.BridgeError(
                            "budget_exceeded", f"{label(url)} is larger than the {limit} byte budget"
                        )
                    if time.monotonic() > deadline:
                        raise _failure(f"{label(url)} took too long to download")
                    for digest in hashes.values():
                        digest.update(chunk)
                    out.write(chunk)
            found = {name: digest.hexdigest() for name, digest in hashes.items()}
            if size is not None and total != size:
                raise _failure(f"{label(url)} is {total} bytes, not the {size} its provider lists", retryable=False)
            for name, expected in (("md5", md5), ("sha256", sha256)):
                if expected and found[name] != expected.lower():
                    raise _failure(f"{label(url)} failed its {name} check", retryable=False)
            os.replace(staged, target)
            return {"size": total, **found}
        finally:
            response.close()
            staged.unlink(missing_ok=True)


def _read_all(response: Response, limit: int, deadline: float, url: str) -> bytes:
    body = bytearray()
    while chunk := response.read(CHUNK):
        body += chunk
        if len(body) > limit:
            raise protocol.BridgeError("budget_exceeded", f"{label(url)} answered with more than {limit} bytes")
        if time.monotonic() > deadline:
            raise _failure(f"{label(url)} took too long to answer")
    return bytes(body)
