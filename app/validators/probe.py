"""Send one HTTP GET through a proxy, for every supported proxy scheme."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address
from urllib.parse import urlparse

import httpx

from app.models.proxy import ProxyEndpoint
from app.utils.proxy_url import format_proxy_url

PROBE_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36"
)
_MAX_BODY_BYTES = 64 * 1024
DEFAULT_CONNECT_TIMEOUT_SECONDS = 2.5


class ProbeError(Exception):
    """Raised when a probe fails for a reason that is not an httpx error."""


@dataclass(frozen=True)
class ProbeResponse:
    status_code: int
    text: str


@lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    # Building a default SSL context loads the whole CA bundle. Doing that once
    # per validated proxy is a real CPU cost on a small NAS, so share one.
    return ssl.create_default_context()


async def probe_get(
    proxy: ProxyEndpoint,
    url: str,
    *,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None = None,
    connect_timeout_seconds: float | None = None,
) -> ProbeResponse:
    """GET ``url`` through ``proxy`` with a hard overall deadline.

    ``connect_timeout_seconds`` bounds the TCP/proxy handshake separately from
    the overall deadline so dead proxies that never answer a SYN fail fast.
    Raises ``TimeoutError``, ``httpx.HTTPError``, ``ProbeError`` or ``OSError``.
    """
    effective_connect_timeout = min(
        timeout_seconds,
        connect_timeout_seconds
        if connect_timeout_seconds is not None
        else DEFAULT_CONNECT_TIMEOUT_SECONDS,
    )
    async with asyncio.timeout(timeout_seconds):
        if transport is None and proxy.scheme == "socks4":
            return await _socks4_get(proxy, url, effective_connect_timeout)
        return await _httpx_get(
            proxy,
            url,
            timeout_seconds,
            transport,
            effective_connect_timeout,
        )


async def _httpx_get(
    proxy: ProxyEndpoint,
    url: str,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
    connect_timeout_seconds: float,
) -> ProbeResponse:
    headers = {"User-Agent": PROBE_USER_AGENT, "Accept": "*/*"}
    timeout = httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds)
    if transport is not None:
        client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers=headers,
        )
    else:
        client = httpx.AsyncClient(
            timeout=timeout,
            proxy=format_proxy_url(proxy),
            verify=shared_ssl_context(),
            follow_redirects=False,
            trust_env=False,
            headers=headers,
        )
    async with client, client.stream("GET", url) as response:
        chunks: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            received += len(chunk)
            if received >= _MAX_BODY_BYTES:
                break
        body = b"".join(chunks)[:_MAX_BODY_BYTES]
        return ProbeResponse(
            status_code=response.status_code,
            text=body.decode(response.charset_encoding or "utf-8", errors="replace"),
        )


async def _socks4_get(
    proxy: ProxyEndpoint,
    url: str,
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> ProbeResponse:
    """Minimal SOCKS4/4a client: httpx (socksio) only speaks SOCKS5."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ProbeError("unsupported_test_url")
    target_host = parsed.hostname
    target_port = parsed.port or (443 if parsed.scheme == "https" else 80)

    async with asyncio.timeout(connect_timeout_seconds):
        reader, writer = await asyncio.open_connection(proxy.host, proxy.port)
    try:
        user_id = (proxy.username or "").encode("ascii", errors="ignore")
        request = bytearray([0x04, 0x01])
        request.extend(target_port.to_bytes(2, "big"))
        try:
            request.extend(IPv4Address(target_host).packed)
            request.extend(user_id + b"\x00")
        except ValueError:
            # SOCKS4a: let the proxy resolve the hostname.
            request.extend(b"\x00\x00\x00\x01")
            request.extend(user_id + b"\x00")
            request.extend(target_host.encode("idna") + b"\x00")
        writer.write(bytes(request))
        await writer.drain()

        reply = await reader.readexactly(8)
        if reply[1] != 0x5A:
            raise ProbeError(f"socks4_rejected_{reply[1]:#04x}")

        if parsed.scheme == "https":
            await writer.start_tls(shared_ssl_context(), server_hostname=target_host)

        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        host_header = target_host if parsed.port is None else f"{target_host}:{parsed.port}"
        writer.write(
            (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                f"User-Agent: {PROBE_USER_AGENT}\r\n"
                "Accept: */*\r\n"
                "Accept-Encoding: identity\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
        )
        await writer.drain()

        raw = bytearray()
        while len(raw) < _MAX_BODY_BYTES:
            chunk = await reader.read(8192)
            if not chunk:
                break
            raw.extend(chunk)
    except asyncio.IncompleteReadError as exc:
        raise ProbeError("socks4_no_reply") from exc
    finally:
        writer.close()
        with contextlib.suppress(TimeoutError, OSError, ssl.SSLError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1)

    return _parse_http_response(bytes(raw))


def _parse_http_response(raw: bytes) -> ProbeResponse:
    head, separator, body = raw.partition(b"\r\n\r\n")
    if not separator:
        raise ProbeError("malformed_http_response")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
        raise ProbeError("malformed_http_response")
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = _dechunk(body)
    return ProbeResponse(status_code=int(parts[1]), text=body.decode("utf-8", errors="replace"))


def _dechunk(body: bytes) -> bytes:
    decoded = bytearray()
    position = 0
    while position < len(body):
        line_end = body.find(b"\r\n", position)
        if line_end < 0:
            break
        try:
            size = int(body[position:line_end].split(b";", 1)[0].strip() or b"0", 16)
        except ValueError:
            break
        if size == 0:
            break
        start = line_end + 2
        decoded.extend(body[start : start + size])
        position = start + size + 2
    return bytes(decoded)


def classify_probe_exception(exc: BaseException) -> str:
    """Stable, low-cardinality error label for a failed probe."""
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, ProbeError):
        return str(exc) or "ProbeError"
    if isinstance(exc, socket.gaierror):
        return "dns_error"
    return exc.__class__.__name__
