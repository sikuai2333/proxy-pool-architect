"""Local HTTP CONNECT proxy gateway.

Listens on a configurable port and forwards traffic through proxies
from the pool. Supports per-connection routing via custom headers:

  X-Proxy-Country: US
  X-Proxy-Scheme: socks5
  X-Proxy-Strategy: best | random | rotate

Usage:
  requests.get("http://httpbin.org/ip", proxies={
      "http": "http://127.0.0.1:7890",
      "https": "http://127.0.0.1:7890",
  })
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import random
import re
from ipaddress import IPv4Address, ip_address

from loguru import logger

from app.models.proxy import ProxyEndpoint, ProxyFilters
from app.services.rule_service import (
    ProxyRuleSet,
    load_selection_policy,
    select_best_from,
)
from app.storage.sqlite_store import SQLiteStore
from app.utils.safe_fetch import is_private_host_literal

_PROXY_CONNECT_TIMEOUT = 10
_RELAY_BUF_SIZE = 65536
_MAX_REQUEST_HEADERS = 100
_TARGET_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


class ProxyGateway:
    def __init__(
        self,
        store: SQLiteStore,
        host: str = "127.0.0.1",
        port: int = 7890,
        default_country: str | None = None,
        default_scheme: str | None = None,
        default_strategy: str = "best",
        block_private_targets: bool = True,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self._store = store
        self._host = host
        self._port = port
        self._default_country = default_country
        self._default_scheme = default_scheme
        self._default_strategy = default_strategy
        self._block_private_targets = block_private_targets
        self._username = username or ""
        self._password = password or ""
        self._server: asyncio.Server | None = None
        self._rotate_index = 0

    @property
    def running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    @property
    def auth_required(self) -> bool:
        return bool(self._username and self._password)

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client, self._host, self._port
        )
        logger.info("Proxy gateway started on {}:{}", self._host, self._port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            logger.info("Proxy gateway stopped")

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=30)
            line = request_line.decode("utf-8", errors="replace").strip()
            if not line:
                writer.close()
                return

            parts = line.split()
            if len(parts) < 3 or parts[0].upper() != "CONNECT":
                await self._respond(writer, b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return

            try:
                host, port = _parse_connect_target(parts[1])
            except ValueError:
                await self._respond(writer, b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return

            # Read headers for per-connection config and optional gateway auth.
            country = self._default_country
            scheme = self._default_scheme
            strategy = self._default_strategy
            proxy_authorization: str | None = None

            for _ in range(_MAX_REQUEST_HEADERS):
                header_line = await asyncio.wait_for(reader.readline(), timeout=10)
                if header_line in (b"\r\n", b"\n", b""):
                    break
                header = header_line.decode("utf-8", errors="replace").strip()
                low = header.lower()
                if low.startswith("x-proxy-country:"):
                    country = header.split(":", 1)[1].strip() or None
                elif low.startswith("x-proxy-scheme:"):
                    scheme = header.split(":", 1)[1].strip() or None
                elif low.startswith("x-proxy-strategy:"):
                    strategy = header.split(":", 1)[1].strip() or self._default_strategy
                elif low.startswith("proxy-authorization:"):
                    proxy_authorization = header.split(":", 1)[1].strip()

            if self.auth_required and not self._authorized(proxy_authorization):
                await self._respond(
                    writer,
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b'Proxy-Authenticate: Basic realm="ProxyPool Gateway"\r\n\r\n',
                )
                return

            if self._block_private_targets and is_private_host_literal(host):
                await self._respond(
                    writer,
                    b"HTTP/1.1 403 Forbidden\r\n"
                    b"X-Proxy-Error: private-target-blocked\r\n\r\n",
                )
                return

            proxy = await self._select_proxy(country, scheme, strategy)
            if proxy is None:
                await self._respond(
                    writer,
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"X-Proxy-Error: no-suitable-proxy\r\n\r\n",
                )
                return

            logger.debug(
                "Gateway CONNECT {}:{} via {} ({}:{})",
                host, port, proxy.id, proxy.host, proxy.port,
            )

            upstream_r, upstream_w = await self._connect_through_proxy(proxy, host, port)
            if upstream_r is None or upstream_w is None:
                await self._respond(
                    writer,
                    b"HTTP/1.1 502 Bad Gateway\r\n"
                    b"X-Proxy-Error: upstream-connect-failed\r\n\r\n",
                )
                return

            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()

            await asyncio.gather(
                _pipe(reader, upstream_w, "client->upstream"),
                _pipe(upstream_r, writer, "upstream->client"),
                return_exceptions=True,
            )
        except (TimeoutError, ConnectionError, OSError):
            pass
        except Exception as exc:
            logger.debug("Gateway client handler error: {}", exc)
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    def _authorized(self, header_value: str | None) -> bool:
        if not header_value:
            return False
        scheme, _, token = header_value.partition(" ")
        if scheme.casefold() != "basic" or not token:
            return False
        expected = base64.b64encode(
            f"{self._username}:{self._password}".encode()
        ).decode("ascii")
        return hmac.compare_digest(token.strip(), expected)

    @staticmethod
    async def _respond(writer: asyncio.StreamWriter, payload: bytes) -> None:
        writer.write(payload)
        await writer.drain()
        writer.close()

    async def _select_proxy(
        self,
        country: str | None,
        scheme: str | None,
        strategy: str,
    ) -> ProxyEndpoint | None:
        if scheme is not None and scheme not in {"http", "https", "socks4", "socks5"}:
            return None
        filters = ProxyFilters(
            country=country,
            scheme=scheme,  # type: ignore[arg-type]
        )

        # Only validated pools (elite, then checked) are eligible. Selecting from
        # every pool would route traffic through raw, cooling-down and dead
        # proxies as well. Dashboard selection rules and source weights apply
        # here too.
        rule_set = await ProxyRuleSet.load(self._store)
        policy = await load_selection_policy(self._store)
        weights = policy.source_weights
        if strategy == "best" and not rule_set.active and not weights:
            return await self._store.get_best_proxy(filters)

        limit = 50 if strategy in {"random", "rotate"} else 500
        candidates = await self._store.list_selectable_proxies(filters, limit=limit)
        allowed = (
            [proxy for proxy in candidates if rule_set.allows(proxy)]
            if rule_set.active
            else candidates
        )
        if not allowed:
            return None

        if strategy == "random":
            return random.choice(allowed)

        if strategy == "rotate":
            proxy = allowed[self._rotate_index % len(allowed)]
            self._rotate_index += 1
            return proxy

        # Default: "best" — highest weighted score in the best pool.
        return select_best_from(allowed, weights)

    async def _connect_through_proxy(
        self,
        proxy: ProxyEndpoint,
        target_host: str,
        target_port: int,
    ) -> tuple[asyncio.StreamReader | None, asyncio.StreamWriter | None]:
        try:
            upstream_r, upstream_w = await asyncio.wait_for(
                asyncio.open_connection(proxy.host, proxy.port),
                timeout=_PROXY_CONNECT_TIMEOUT,
            )
        except (TimeoutError, OSError):
            return None, None

        if proxy.scheme in ("socks5", "socks4"):
            try:
                ok = await self._socks_handshake(
                    upstream_r,
                    upstream_w,
                    target_host,
                    target_port,
                    proxy.scheme,
                    username=proxy.username,
                    password=proxy.password,
                )
            except (TimeoutError, OSError, UnicodeError, asyncio.IncompleteReadError):
                ok = False
            if not ok:
                upstream_w.close()
                return None, None
            return upstream_r, upstream_w

        # HTTP proxy — send CONNECT. IPv6 literals must stay bracketed in the
        # request line and Host header (RFC 9110 authority-form).
        authority = _format_authority(target_host, target_port)
        req_lines = [
            f"CONNECT {authority} HTTP/1.1",
            f"Host: {authority}",
        ]
        if proxy.username and proxy.password:
            creds = base64.b64encode(
                f"{proxy.username}:{proxy.password}".encode()
            ).decode()
            req_lines.append(f"Proxy-Authorization: Basic {creds}")
        req_lines.append("")
        req_lines.append("")

        try:
            upstream_w.write("\r\n".join(req_lines).encode())
            await upstream_w.drain()

            resp_line = await asyncio.wait_for(
                upstream_r.readline(), timeout=_PROXY_CONNECT_TIMEOUT
            )
            status = resp_line.decode("utf-8", errors="replace").strip()

            # Drain remaining headers
            while True:
                h = await asyncio.wait_for(upstream_r.readline(), timeout=10)
                if h in (b"\r\n", b"\n", b""):
                    break
        except (TimeoutError, OSError, ValueError):
            # Previously a slow upstream leaked this socket and surfaced as a
            # generic handler error instead of a 502.
            upstream_w.close()
            return None, None

        status_parts = status.split()
        if len(status_parts) >= 2 and status_parts[1] == "200":
            return upstream_r, upstream_w

        logger.debug("Upstream proxy {} returned: {}", proxy.id, status)
        upstream_w.close()
        return None, None

    async def _socks_handshake(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        target_host: str,
        target_port: int,
        version: str,
        username: str | None = None,
        password: str | None = None,
    ) -> bool:
        if version == "socks5":
            # Greeting: offer username/password auth only when we have credentials.
            has_credentials = bool(username)
            writer.write(b"\x05\x02\x00\x02" if has_credentials else b"\x05\x01\x00")
            await writer.drain()
            resp = await asyncio.wait_for(
                reader.readexactly(2), timeout=_PROXY_CONNECT_TIMEOUT
            )
            if resp[0] != 0x05:
                return False
            if resp[1] == 0x02 and has_credentials:
                user_bytes = (username or "").encode()[:255]
                pass_bytes = (password or "").encode()[:255]
                writer.write(
                    bytes([0x01, len(user_bytes)])
                    + user_bytes
                    + bytes([len(pass_bytes)])
                    + pass_bytes
                )
                await writer.drain()
                auth = await asyncio.wait_for(
                    reader.readexactly(2), timeout=_PROXY_CONNECT_TIMEOUT
                )
                if auth[1] != 0x00:
                    return False
            elif resp[1] != 0x00:
                return False

            # CONNECT request with the proper ATYP for IPv4 / IPv6 / domain.
            req = bytearray([0x05, 0x01, 0x00])
            req.extend(_encode_socks5_address(target_host))
            req.extend(target_port.to_bytes(2, "big"))
            writer.write(bytes(req))
            await writer.drain()

            return await self._read_socks5_reply(reader)

        # SOCKS4 / SOCKS4a
        if version == "socks4":
            import socket

            try:
                address = ip_address(target_host)
            except ValueError:
                address = None
            if address is not None and not isinstance(address, IPv4Address):
                # SOCKS4 cannot carry IPv6 destinations.
                return False
            try:
                if address is None:
                    raise OSError("not an IPv4 literal")
                addr = socket.inet_aton(target_host)
                req = bytearray([0x04, 0x01])
                req.extend(target_port.to_bytes(2, "big"))
                req.extend(addr)
                req.append(0x00)
            except OSError:
                # SOCKS4a: let the proxy resolve the hostname.
                host_bytes = target_host.encode("ascii")
                req = bytearray([0x04, 0x01])
                req.extend(target_port.to_bytes(2, "big"))
                req.extend(b"\x00\x00\x00\x01")
                req.append(0x00)
                req.extend(host_bytes)
                req.append(0x00)
            writer.write(bytes(req))
            await writer.drain()
            reply = await asyncio.wait_for(
                reader.readexactly(8), timeout=_PROXY_CONNECT_TIMEOUT
            )
            return reply[1] == 0x5A

        return False

    async def _read_socks5_reply(self, reader: asyncio.StreamReader) -> bool:
        # Read the whole reply (VER REP RSV ATYP BND.ADDR BND.PORT). A partial
        # read would leave reply bytes in the stream and corrupt the tunnel.
        header = await asyncio.wait_for(
            reader.readexactly(4), timeout=_PROXY_CONNECT_TIMEOUT
        )
        if header[0] != 0x05 or header[1] != 0x00:
            return False
        atyp = header[3]
        if atyp == 0x01:
            remaining = 6
        elif atyp == 0x04:
            remaining = 18
        elif atyp == 0x03:
            length = await asyncio.wait_for(
                reader.readexactly(1), timeout=_PROXY_CONNECT_TIMEOUT
            )
            remaining = length[0] + 2
        else:
            return False
        await asyncio.wait_for(
            reader.readexactly(remaining), timeout=_PROXY_CONNECT_TIMEOUT
        )
        return True


def _parse_connect_target(target: str) -> tuple[str, int]:
    """Parse ``host:port`` / ``[v6]:port`` / ``host`` into ``(host, port)``."""
    if target.startswith("["):
        end = target.find("]")
        if end <= 1:
            raise ValueError("invalid IPv6 target")
        host = target[1:end]
        remainder = target[end + 1 :]
        if remainder == "":
            port = 443
        elif remainder.startswith(":"):
            port = int(remainder[1:])
        else:
            raise ValueError("invalid CONNECT target")
    else:
        colon_count = target.count(":")
        if colon_count == 1:
            host, port_str = target.rsplit(":", 1)
            port = int(port_str)
        else:
            # No colon, or a bare IPv6 literal without brackets/port.
            host, port = target, 443
    if not host or not _TARGET_RE.fullmatch(host):
        raise ValueError("invalid CONNECT target")
    if not 1 <= port <= 65535:
        raise ValueError("invalid CONNECT target")
    return host, port


def _format_authority(host: str, port: int) -> str:
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _encode_socks5_address(host: str) -> bytes:
    try:
        address = ip_address(host)
    except ValueError:
        host_bytes = host.encode("idna")[:255]
        return bytes([0x03, len(host_bytes)]) + host_bytes
    if isinstance(address, IPv4Address):
        return b"\x01" + address.packed
    return b"\x04" + address.packed


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    _label: str,
) -> None:
    try:
        while True:
            data = await reader.read(_RELAY_BUF_SIZE)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (TimeoutError, ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()
        with contextlib.suppress(Exception):
            writer.close()
