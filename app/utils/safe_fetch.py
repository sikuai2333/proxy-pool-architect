"""Bounded, SSRF-aware text download helper shared by providers and URL import."""

from __future__ import annotations

import asyncio
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urljoin, urlparse

import httpx

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36"
)

_FAKE_IP_NETWORK = ip_network("198.18.0.0/15")


class SafeFetchError(Exception):
    """Raised when a download is refused or fails."""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def is_private_address(address: IPv4Address | IPv6Address) -> bool:
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def is_private_host_literal(host: str) -> bool:
    """Cheap check for hosts that are obviously local without resolving DNS."""
    lowered = host.casefold().rstrip(".")
    if lowered == "localhost" or lowered.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        address = ip_address(lowered.strip("[]"))
    except ValueError:
        return False
    return is_private_address(address)


async def resolves_to_private(host: str) -> bool:
    """True when ``host`` is, or resolves to, a non-public address."""
    if is_private_host_literal(host):
        return True
    try:
        ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return False

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        # Unresolvable hosts fail later in the HTTP client with a clear error.
        return False
    for info in infos:
        try:
            address = ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if address in _FAKE_IP_NETWORK:
            # Clash/mihomo/sing-box "fake-ip" DNS answers every lookup with an
            # address from 198.18.0.0/15. Treating that as private would break
            # URL imports on any machine behind such a transparent proxy. A
            # literal 198.18.x.x URL is still rejected above.
            continue
        if is_private_address(address):
            return True
    return False


async def fetch_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    block_private: bool = False,
) -> str:
    """GET ``url`` and return its text.

    Redirects are followed manually (at most ``MAX_REDIRECTS``) so that every
    hop is re-validated, and the body is streamed with a hard size cap so a
    hostile or huge source cannot exhaust memory.
    """
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        parsed = urlparse(current)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise SafeFetchError("only http and https URLs are supported", status_code=400)
        if block_private and await resolves_to_private(parsed.hostname):
            raise SafeFetchError(
                "private or local source URLs are blocked by settings",
                status_code=400,
            )

        try:
            async with client.stream(
                "GET",
                current,
                follow_redirects=False,
                headers={"User-Agent": BROWSER_USER_AGENT, "Accept": "*/*"},
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise SafeFetchError("redirect without location")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise SafeFetchError(f"HTTP {response.status_code}")

                declared = response.headers.get("content-length")
                if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                    raise SafeFetchError(
                        f"content exceeds {max_bytes} bytes", status_code=413
                    )
                chunks: list[bytes] = []
                received = 0
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > max_bytes:
                        raise SafeFetchError(
                            f"content exceeds {max_bytes} bytes", status_code=413
                        )
                    chunks.append(chunk)
                encoding = response.charset_encoding or "utf-8"
        except httpx.HTTPError as exc:
            raise SafeFetchError(exc.__class__.__name__) from exc

        try:
            return b"".join(chunks).decode(encoding, errors="replace")
        except LookupError:
            return b"".join(chunks).decode("utf-8", errors="replace")

    raise SafeFetchError("too many redirects")
