"""Discover this host's public egress address(es) for anonymity checks."""

from __future__ import annotations

import json
from time import monotonic

import httpx
from loguru import logger

_CACHE_SECONDS = 3600.0


class OriginalIpResolver:
    """Ask an IP echo endpoint directly (no proxy) and cache the answer."""

    def __init__(self, echo_url: str, timeout_seconds: float = 10.0) -> None:
        self._echo_url = echo_url
        self._timeout = httpx.Timeout(timeout_seconds)
        self._cached: set[str] = set()
        self._cached_at: float | None = None

    async def resolve(self) -> set[str]:
        if self._cached_at is not None and monotonic() - self._cached_at < _CACHE_SECONDS:
            return set(self._cached)

        found: set[str] = set()
        # Default route first, then forced IPv4: proxies are reached over IPv4,
        # so that is the address a transparent proxy would forward.
        transports: list[httpx.AsyncHTTPTransport | None] = [
            None,
            httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
        ]
        for transport in transports:
            try:
                if transport is None:
                    client = httpx.AsyncClient(timeout=self._timeout)
                else:
                    client = httpx.AsyncClient(timeout=self._timeout, transport=transport)
                async with client:
                    response = await client.get(self._echo_url)
                found.update(_extract_ips(response.text))
            except (httpx.HTTPError, OSError, ValueError):
                continue

        if found:
            self._cached = found
            self._cached_at = monotonic()
        else:
            logger.warning(
                "Could not determine the public egress IP; transparent proxies that "
                "hide it in unusual headers may be misclassified. Set VALIDATOR_ORIGINAL_IP."
            )
        return set(found)


def _extract_ips(body: str) -> set[str]:
    try:
        payload = json.loads(body)
    except ValueError:
        return {body.strip()} if body.strip() and len(body.strip()) < 64 else set()
    if not isinstance(payload, dict):
        return set()
    value = payload.get("origin") or payload.get("ip") or ""
    return {part.strip() for part in str(value).split(",") if part.strip()}
