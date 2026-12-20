"""Subscription export formats (Clash, V2Ray base64, plain text)."""

from __future__ import annotations

import base64
from urllib.parse import quote

import yaml

from app.models.api_key import ApiKey, SubscriptionFormat
from app.models.proxy import ProxyEndpoint, ProxyFilters
from app.services.rule_service import ProxyRuleSet
from app.storage.sqlite_store import SQLiteStore
from app.utils.proxy_url import format_proxy_url

SUBSCRIPTION_LIMIT = 500
CLASH_CONTENT_TYPE = "text/yaml; charset=utf-8"
TEXT_CONTENT_TYPE = "text/plain; charset=utf-8"


async def collect_subscription_proxies(
    store: SQLiteStore,
    key: ApiKey,
    limit: int = SUBSCRIPTION_LIMIT,
) -> list[ProxyEndpoint]:
    """High-anonymity validated proxies allowed by the key and selection rules."""
    filters = ProxyFilters(
        anonymity="elite",
        schemes=list(key.allowed_schemes) or None,
        countries=list(key.allowed_countries) or None,
    )
    candidates = await store.list_selectable_proxies(filters, limit=limit)
    rule_set = await ProxyRuleSet.load(store)
    if not rule_set.active:
        return candidates
    return [proxy for proxy in candidates if rule_set.allows(proxy)]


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
        if proxy.username is not None:
            entry["username"] = proxy.username
        if proxy.password is not None:
            entry["password"] = proxy.password
        clash_proxies.append(entry)
        names.append(name)

    group_members = [*names, "DIRECT"] if names else ["DIRECT"]
    config: dict[str, object] = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "proxies": clash_proxies,
        "proxy-groups": [
            {"name": "PROXY", "type": "select", "proxies": group_members},
        ],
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
