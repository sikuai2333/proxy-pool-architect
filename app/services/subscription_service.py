"""Subscription export formats (Clash, V2Ray base64, plain text)."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import quote

import yaml

from app.models.api_key import ApiKey, SubscriptionFormat
from app.models.proxy import ProxyAnonymity, ProxyEndpoint, ProxyFilters, ProxyPool
from app.services.rule_service import ProxyRuleSet
from app.storage.sqlite_store import SQLiteStore
from app.utils.proxy_url import format_proxy_url

SUBSCRIPTION_LIMIT = 30
SUBSCRIPTION_MAX_LIMIT = 500
CLASH_CONTENT_TYPE = "text/yaml; charset=utf-8"
TEXT_CONTENT_TYPE = "text/plain; charset=utf-8"
CLASH_AUTO_GROUP = "AUTO"
CLASH_HEALTH_CHECK_URL = "http://www.gstatic.com/generate_204"


async def collect_subscription_proxies(
    store: SQLiteStore,
    key: ApiKey,
    limit: int | None = None,
) -> list[ProxyEndpoint]:
    """Fresh elite/anonymous proxies allowed by the key, capped for local use.

    Subscription settings live on the API key so the same key can still be
    used for high-volume programmatic ``/api/proxy*`` calls without bloating
    the Clash/V2Ray/Text subscription with hundreds of nodes.
    """
    requested = limit if limit is not None else key.subscription_limit
    requested = max(1, min(requested, SUBSCRIPTION_MAX_LIMIT))
    anonymities = cast(list[ProxyAnonymity], list(key.subscription_anonymities))
    if not anonymities:
        anonymities = ["elite", "anonymous"]
    checked_since: str | None = None
    if key.subscription_max_age_seconds > 0:
        checked_since = (
            datetime.now(UTC) - timedelta(seconds=key.subscription_max_age_seconds)
        ).isoformat()

    filters = ProxyFilters(
        anonymities=anonymities,
        schemes=list(key.allowed_schemes) or None,
        countries=list(key.allowed_countries) or None,
        checked_since=checked_since,
    )
    rule_set = await ProxyRuleSet.load(store)
    candidate_limit = (
        requested
        if not rule_set.active
        else min(SUBSCRIPTION_MAX_LIMIT, max(requested * 5, 200))
    )
    candidates = await store.list_selectable_proxies(filters, limit=candidate_limit)
    if rule_set.active:
        candidates = [proxy for proxy in candidates if rule_set.allows(proxy)]

    # Prefer elite pool, then higher score and lower latency; ties stable.
    candidates.sort(key=_subscription_rank)
    return candidates[:requested]


def _subscription_rank(proxy: ProxyEndpoint) -> tuple[int, int, int]:
    pool_priority: dict[ProxyPool, int] = {"elite": 0, "checked": 1}
    latency = proxy.latency_ms if proxy.latency_ms is not None else 10**9
    return (pool_priority.get(proxy.status, 2), -proxy.score, latency)


def render_plain_text(proxies: list[ProxyEndpoint]) -> str:
    if not proxies:
        return ""
    lines = [format_proxy_url(proxy, include_credentials=True) for proxy in proxies]
    return "\n".join(lines) + "\n"


def render_v2ray(proxies: list[ProxyEndpoint]) -> str:
    lines = [
        _v2ray_uri(proxy, _display_name(index, proxy))
        for index, proxy in enumerate(proxies)
    ]
    if not lines:
        return ""
    payload = "\n".join(lines).encode("utf-8")
    return base64.b64encode(payload).decode("ascii") + "\n"


def render_clash(proxies: list[ProxyEndpoint]) -> str:
    clash_proxies: list[dict[str, object]] = []
    names: list[str] = []
    for index, proxy in enumerate(proxies):
        # Clash has no SOCKS4 client; leave those endpoints to the other formats.
        if proxy.scheme == "socks4":
            continue
        name = _display_name(index, proxy)
        entry: dict[str, object] = {
            "name": name,
            "type": "socks5" if proxy.scheme == "socks5" else "http",
            "server": proxy.host,
            "port": proxy.port,
        }
        if proxy.scheme == "https":
            entry["tls"] = True
        if proxy.scheme == "socks5":
            entry["udp"] = False
        if proxy.username:
            entry["username"] = proxy.username
        if proxy.password:
            entry["password"] = proxy.password
        clash_proxies.append(entry)
        names.append(name)

    proxy_groups: list[dict[str, object]] = []
    if names:
        proxy_groups.append(
            {
                "name": CLASH_AUTO_GROUP,
                "type": "url-test",
                "proxies": names,
                "url": CLASH_HEALTH_CHECK_URL,
                "interval": 300,
                "tolerance": 50,
            }
        )
        proxy_groups.append(
            {
                "name": "PROXY",
                "type": "select",
                "proxies": [CLASH_AUTO_GROUP, *names, "DIRECT"],
            }
        )
    else:
        proxy_groups.append({"name": "PROXY", "type": "select", "proxies": ["DIRECT"]})

    config: dict[str, object] = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "proxies": clash_proxies,
        "proxy-groups": proxy_groups,
        "rules": ["MATCH,PROXY"],
    }
    return str(yaml.safe_dump(config, sort_keys=False, allow_unicode=True))


def render_subscription(proxies: list[ProxyEndpoint], fmt: SubscriptionFormat) -> str:
    if fmt == "clash":
        return render_clash(proxies)
    if fmt == "v2ray":
        return render_v2ray(proxies)
    return render_plain_text(proxies)


def _display_name(index: int, proxy: ProxyEndpoint) -> str:
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    country = proxy.country or "XX"
    return f"{index + 1:03d}-{country}-{proxy.scheme}-{host}:{proxy.port}"


def _v2ray_uri(proxy: ProxyEndpoint, name: str) -> str:
    credentials = ""
    if proxy.username is not None:
        raw = f"{proxy.username}:{proxy.password or ''}".encode()
        encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        credentials = f"{encoded}@"
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    return f"{proxy.scheme}://{credentials}{host}:{proxy.port}#{quote(name, safe='')}"
