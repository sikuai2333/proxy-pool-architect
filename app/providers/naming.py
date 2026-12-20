"""Provider naming helpers shared by settings, config files and the dashboard."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from app.providers.base import ProxyProvider

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_NAME_LENGTH = 120


def derive_source_name(url: str) -> str:
    """Derive a short, readable provider name from a proxy list URL.

    The host alone is not enough: two lists served from the same host (very
    common for GitHub mirrors and CDNs) would otherwise collide and one would
    silently shadow the other.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "unknown").lower()
    path = parsed.path.strip("/")

    # GitHub raw URLs: raw.githubusercontent.com/user/repo/branch/file.txt
    if host == "raw.githubusercontent.com":
        parts = [part for part in path.split("/") if part]
        if len(parts) >= 4:
            filename = parts[-1].removesuffix(".txt")
            return f"{parts[0]}/{parts[1]}/{filename}".lower()[:_MAX_NAME_LENGTH]

    slug_parts = [
        cleaned
        for cleaned in (_SLUG_RE.sub("-", part).strip("-") for part in path.split("/"))
        if cleaned
    ]
    base = host.replace(".", "-") or "source"
    candidate = f"{base}-{'-'.join(slug_parts[-2:])}" if slug_parts else base
    return candidate.lower()[:_MAX_NAME_LENGTH] or "source"


def ensure_unique_names(providers: list[ProxyProvider]) -> list[ProxyProvider]:
    """Keep every provider; rename later duplicates instead of dropping them."""
    seen: set[str] = set()
    unique: list[ProxyProvider] = []
    for provider in providers:
        base = provider.name
        name = base
        counter = 2
        while name in seen:
            name = f"{base}-{counter}"
            counter += 1
        seen.add(name)
        if name != base:
            provider.name = name
        unique.append(provider)
    return unique
