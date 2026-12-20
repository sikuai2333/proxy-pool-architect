import json
import re
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address, ip_address
from time import perf_counter
from typing import Any

import httpx

from app.models.proxy import ProxyAnonymity, ProxyEndpoint
from app.models.validation import ValidationResult
from app.validators.base import ProxyValidator
from app.validators.probe import classify_probe_exception, probe_get

# Headers that carry (or usually carry) the client's address.
CLIENT_IP_HEADER_NAMES = {
    "forwarded",
    "x-forwarded-for",
    "x-real-ip",
    "x-client-ip",
    "client-ip",
    "x-originating-ip",
    "x-remote-ip",
    "x-remote-addr",
    "forwarded-for",
    "x-cluster-client-ip",
}
# Headers that only reveal that a proxy sits in between.
PROXY_REVEAL_HEADER_NAMES = {
    "via",
    "x-proxy-id",
    "proxy-connection",
    "x-forwarded-host",
    "x-forwarded-server",
    "x-forwarded-proto",
    "x-bluecoat-via",
    "x-cache",
    "x-squid-error",
}
LEAK_HEADER_NAMES = CLIENT_IP_HEADER_NAMES | {"via"}
_IP_SPLIT_RE = re.compile(r"[,\s]+")
# Token-level patterns with boundary checks: a plain substring test would let
# 203.0.113.5 match inside 203.0.113.50.
_IPV4_TOKEN_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6_TOKEN_RE = re.compile(
    r"(?<![0-9A-Fa-f:])\[?([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})\]?(?![0-9A-Fa-f:])"
)

IPAddress = IPv4Address | IPv6Address


def _normalize_address(value: str) -> IPAddress | None:
    try:
        address = ip_address(value.strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _extract_addresses(text: str) -> set[IPAddress]:
    found: set[IPAddress] = set()
    for match in _IPV4_TOKEN_RE.finditer(text):
        address = _normalize_address(match.group(0))
        if address is not None:
            found.add(address)
    for match in _IPV6_TOKEN_RE.finditer(text):
        address = _normalize_address(match.group(1))
        if address is not None:
            found.add(address)
    return found


class AnonymityValidator(ProxyValidator):
    """Classify how much an HTTP proxy reveals to the target server.

    * ``transparent`` - the caller's real address reaches the target.
    * ``anonymous``   - the real address is hidden but the target can tell a
      proxy is in use (``Via`` and friends).
    * ``elite``       - the request looks like it came straight from the proxy.

    Two things matter for this to mean anything:

    1. The test URL must be plain ``http://``. Through an ``https://`` URL the
       proxy only tunnels encrypted bytes (CONNECT) and cannot add headers, so
       every working proxy would look "elite".
    2. The real egress address should be known (``original_ips``); otherwise a
       proxy that forwards it in an unusual header goes unnoticed.

    SOCKS proxies relay raw TCP and cannot inject HTTP headers, so they are
    classified as elite without an extra request.
    """

    def __init__(
        self,
        test_url: str,
        timeout_seconds: float = 10.0,
        original_ip: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        original_ips: Iterable[str] | None = None,
        connect_timeout_seconds: float | None = None,
    ) -> None:
        self._test_url = test_url
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._connect_timeout_seconds = connect_timeout_seconds
        ips = {ip.strip() for ip in (original_ips or []) if ip and ip.strip()}
        if original_ip:
            ips.add(original_ip.strip())
        self._original_ips = ips

    @property
    def original_ips(self) -> set[str]:
        return set(self._original_ips)

    def set_original_ips(self, ips: Iterable[str]) -> None:
        self._original_ips = {ip.strip() for ip in ips if ip and ip.strip()}

    async def validate(
        self,
        proxy: ProxyEndpoint,
        timeout_seconds: float | None = None,
    ) -> ValidationResult:
        if self._transport is None and proxy.scheme in {"socks4", "socks5"}:
            return ValidationResult(validator="anonymity", ok=True, anonymity="elite")

        effective_timeout = (
            timeout_seconds if timeout_seconds is not None else self._timeout_seconds
        )
        started_at = perf_counter()
        try:
            response = await probe_get(
                proxy,
                self._test_url,
                timeout_seconds=effective_timeout,
                transport=self._transport,
                connect_timeout_seconds=self._connect_timeout_seconds,
            )
        except Exception as exc:
            return ValidationResult(
                validator="anonymity",
                ok=False,
                error=classify_probe_exception(exc),
                latency_ms=self._elapsed_ms(started_at),
            )

        latency_ms = self._elapsed_ms(started_at)
        if response.status_code >= 400:
            return ValidationResult(
                validator="anonymity",
                ok=False,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error=f"status_{response.status_code}",
            )

        anonymity = self._classify_anonymity(response.text)
        if anonymity is None:
            return ValidationResult(
                validator="anonymity",
                ok=False,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error="unexpected_response",
            )
        return ValidationResult(
            validator="anonymity",
            ok=True,
            latency_ms=latency_ms,
            status_code=response.status_code,
            anonymity=anonymity,
        )

    def _classify_anonymity(self, body: str) -> ProxyAnonymity | None:
        payload = self._parse_payload(body)
        if payload is None:
            # Not the echo endpoint's JSON: the proxy answered with its own page.
            return None

        known_addresses: set[IPAddress] = set()
        unparseable_originals: set[str] = set()
        for ip in self._original_ips:
            normalized = _normalize_address(ip)
            if normalized is None:
                unparseable_originals.add(ip)
            else:
                known_addresses.add(normalized)
        if known_addresses and _extract_addresses(body) & known_addresses:
            return "transparent"
        if unparseable_originals and any(ip in body for ip in unparseable_originals):
            return "transparent"

        header_names = {str(name).lower() for name in payload["headers"]}
        origin_chain = [
            part for part in _IP_SPLIT_RE.split(str(payload.get("origin", ""))) if part
        ]
        forwards_client_ip = bool(header_names & CLIENT_IP_HEADER_NAMES) or len(origin_chain) > 1
        reveals_proxy = bool(header_names & PROXY_REVEAL_HEADER_NAMES)

        if forwards_client_ip:
            # With a known real address we already proved it is not in the
            # response, so the forwarded value is something else. Without one
            # we must assume the worst.
            return "anonymous" if self._original_ips else "transparent"
        if reveals_proxy:
            return "anonymous"
        return "elite"

    @staticmethod
    def _parse_payload(body: str) -> dict[str, Any] | None:
        try:
            payload = json.loads(body)
        except ValueError:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("headers"), dict):
            return None
        return payload

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return max(round((perf_counter() - started_at) * 1000), 0)
