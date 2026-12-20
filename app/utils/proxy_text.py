from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any, Literal
from urllib.parse import urlparse

import yaml

from app.models.proxy import ProxyEndpoint
from app.models.url_import import ProxyListFileType, SubscriptionDetectedFormat
from app.utils.proxy_url import ProxyUrlParseError, parse_proxy_url
from app.utils.safe_fetch import is_private_host_literal

_IPV4 = r"(?:\d{1,3}\.){3}\d{1,3}"
_HOSTNAME = r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}"
_FULL_PROXY_RE = re.compile(
    r"(?P<proxy>"
    r"(?P<scheme>https?|socks4a?|socks5h?)://"
    r"(?:(?P<username>[^:@/\s]+)(?::(?P<password>[^@/\s]*))?@)?"
    rf"(?P<host>\[[0-9A-Fa-f:.]+\]|{_IPV4}|[A-Za-z0-9.-]+)"
    r":(?P<port>\d{1,5})"
    r")",
    re.IGNORECASE,
)
# user:pass@1.2.3.4:8080
_CRED_AT_HOST_RE = re.compile(
    r"(?<![^\s,;|])(?P<username>[^:@/\s]+):(?P<password>[^@/\s]*)@"
    rf"(?P<host>\[[0-9A-Fa-f:.]+\]|{_IPV4}|{_HOSTNAME}):(?P<port>\d{{1,5}})(?!\d)"
)
# 1.2.3.4:8080:user:pass (common export format of paid proxy vendors)
_HOST_PORT_CRED_RE = re.compile(
    rf"^(?P<host>{_IPV4}):(?P<port>\d{{1,5}}):(?P<username>[^:\s]+):(?P<password>[^:\s]+)$"
)
# 1.2.3.4:8080 / "1.2.3.4 8080" / "1.2.3.4,8080" / <td>1.2.3.4</td><td>8080</td>
_IPV4_PORT_RE = re.compile(
    rf"(?<![\d.])(?P<host>{_IPV4})"
    r"(?:\s*</td>\s*<td[^>]*>\s*|\s*[:,;|]\s*|[ \t]+)"
    r"(?P<port>\d{1,5})(?!\d)"
)
_IPV6_PORT_RE = re.compile(r"(?P<host>\[[0-9A-Fa-f:.]+\]):(?P<port>\d{1,5})(?!\d)")
# example.com:8080 - only accepted when it is the whole token, to avoid turning
# prose such as "Updated: 12:30" into a proxy.
_HOSTNAME_PORT_RE = re.compile(rf"^(?P<host>{_HOSTNAME}):(?P<port>\d{{1,5}})$")
_SCHEME_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(https?|socks4a?|socks5h?)(?![A-Za-z0-9])", re.I)
_SCHEME_ALIASES = {"socks4a": "socks4", "socks5h": "socks5"}
_JSON_HOST_KEYS = ("ip", "host", "addr", "address", "server")
_JSON_SCHEME_KEYS = ("protocol", "type", "scheme", "protocols")
_ADAPTER_URI_RE = re.compile(
    r"^(vmess|vless|trojan|ssr?|hysteria2?|hy2|tuic|wireguard|snell)://", re.IGNORECASE
)
_BASE64_CHARS_RE = re.compile(r"^[A-Za-z0-9+/=\s_-]+$")
_DIRECT_SCHEMES = {"http", "https", "socks4", "socks5"}
_ADAPTER_SCHEMES = {
    "vmess",
    "vless",
    "trojan",
    "ss",
    "ssr",
    "hysteria",
    "hysteria2",
    "hy2",
    "tuic",
    "wireguard",
    "snell",
}
_CLASH_DIRECT_TYPES = {"http", "socks4", "socks5"}
_CLASH_ADAPTER_TYPES = {
    "vmess",
    "vless",
    "trojan",
    "ss",
    "ssr",
    "hysteria",
    "hysteria2",
    "hy2",
    "tuic",
    "wireguard",
    "snell",
}


@dataclass(frozen=True)
class ProxyTextParseResult:
    proxies: list[ProxyEndpoint]
    fetched_count: int
    invalid_count: int

    @property
    def valid_count(self) -> int:
        return len(self.proxies)


SubscriptionConnectionMode = Literal["direct", "core_adapter", "unsupported"]


@dataclass(frozen=True)
class ParsedSubscriptionEntry:
    protocol: str
    connection_mode: SubscriptionConnectionMode
    proxy: ProxyEndpoint | None = None


@dataclass(frozen=True)
class SubscriptionParseResult:
    detected_format: SubscriptionDetectedFormat
    entries: list[ParsedSubscriptionEntry]
    fetched_count: int
    invalid_count: int

    @property
    def direct_supported_count(self) -> int:
        return sum(1 for entry in self.entries if entry.connection_mode == "direct")

    @property
    def adapter_required_count(self) -> int:
        return sum(1 for entry in self.entries if entry.connection_mode == "core_adapter")

    @property
    def unsupported_count(self) -> int:
        return sum(1 for entry in self.entries if entry.connection_mode == "unsupported")

    @property
    def valid_count(self) -> int:
        return self.direct_supported_count + self.adapter_required_count

    @property
    def proxies(self) -> list[ProxyEndpoint]:
        return [entry.proxy for entry in self.entries if entry.proxy is not None]

    @property
    def detected_protocols(self) -> list[str]:
        return sorted({entry.protocol for entry in self.entries})

    @property
    def supported_connection_modes(self) -> list[Literal["direct", "core_adapter"]]:
        modes: list[Literal["direct", "core_adapter"]] = []
        if self.direct_supported_count:
            modes.append("direct")
        if self.adapter_required_count:
            modes.append("core_adapter")
        return modes


def extract_proxies_from_text(
    content: str,
    *,
    file_type: ProxyListFileType,
    source: str,
) -> ProxyTextParseResult:
    """Extract direct proxies from a plain-text / JSON / HTML proxy list.

    ``fetched_count`` is the number of lines that looked like proxy entries and
    ``invalid_count`` the number of non-empty, non-comment lines that could not
    be turned into a usable public proxy.
    """
    default_scheme = _default_scheme(file_type)
    proxies: list[ProxyEndpoint] = []
    fetched_count = 0
    invalid_count = 0

    json_candidates = _extract_json_document_candidates(content, default_scheme)
    if json_candidates is not None:
        candidates_per_line: list[str | None] = list(json_candidates)
    else:
        candidates_per_line = [
            _extract_candidate(line, default_scheme=default_scheme)
            for line in _iter_payload_lines(content)
        ]

    seen: set[str] = set()
    for candidate in candidates_per_line:
        if candidate is None:
            invalid_count += 1
            continue
        fetched_count += 1
        proxy = _build_public_proxy(candidate, source=source)
        if proxy is None:
            invalid_count += 1
            continue
        if proxy.id in seen:
            continue
        seen.add(proxy.id)
        proxies.append(proxy)

    return ProxyTextParseResult(
        proxies=proxies,
        fetched_count=fetched_count,
        invalid_count=invalid_count,
    )


def parse_subscription_content(
    content: str,
    *,
    file_type: ProxyListFileType,
    source: str,
) -> SubscriptionParseResult:
    if file_type == "clash":
        return _parse_clash_or_text(content, source=source, fallback_default_scheme="http")

    if file_type == "v2ray":
        decoded = _maybe_decode_base64_text(content)
        text = decoded or content
        return _parse_uri_subscription_text(
            text,
            source=source,
            detected_format="base64_uri_list" if decoded else "v2ray_uri_list",
            default_scheme=None,
        )

    if file_type == "auto":
        clash_result = _try_parse_clash(content, source=source)
        if clash_result is not None:
            return clash_result

        decoded = _maybe_decode_base64_text(content)
        if decoded is not None and _looks_like_uri_subscription(decoded):
            return _parse_uri_subscription_text(
                decoded,
                source=source,
                detected_format="base64_uri_list",
                default_scheme=None,
            )

        return _parse_uri_subscription_text(
            content,
            source=source,
            detected_format="plain_text",
            default_scheme="http",
        )

    if file_type in {"http", "https", "socks4", "socks5", "all"}:
        default_scheme = _default_scheme(file_type)
        # API-style sources (geonode and friends) return one JSON document
        # rather than one line per proxy. Handle them the same way the plain
        # list parser does, otherwise importing such a URL stores nothing.
        json_candidates = _extract_json_document_candidates(content, default_scheme)
        if json_candidates is not None:
            return _entries_from_candidates(
                json_candidates,
                source=source,
                detected_format="plain_text",
            )
        return _parse_uri_subscription_text(
            content,
            source=source,
            detected_format="plain_text",
            default_scheme=default_scheme,
        )

    return _parse_uri_subscription_text(
        content,
        source=source,
        detected_format="plain_text",
        default_scheme="http",
    )


def _iter_payload_lines(content: str) -> list[str]:
    lines: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "//")):
            continue
        lines.append(line)
    return lines


def _extract_candidate(line: str, *, default_scheme: str | None) -> str | None:
    """Return a ``scheme://[user:pass@]host:port`` URL found in ``line``."""
    full_match = _FULL_PROXY_RE.search(line)
    if full_match is not None:
        scheme = full_match.group("scheme").lower()
        scheme = _SCHEME_ALIASES.get(scheme, scheme)
        return f"{scheme}://{full_match.group('proxy').split('://', 1)[1]}"

    if line.startswith("{") and line.endswith("}"):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            return _candidate_from_json_object(payload, default_scheme)

    scheme = _line_scheme_hint(line) or default_scheme
    if scheme is None:
        return None

    cred_at = _CRED_AT_HOST_RE.search(line)
    if cred_at is not None:
        return (
            f"{scheme}://{cred_at.group('username')}:{cred_at.group('password')}"
            f"@{cred_at.group('host')}:{cred_at.group('port')}"
        )

    host_port_cred = _HOST_PORT_CRED_RE.match(line)
    if host_port_cred is not None:
        return (
            f"{scheme}://{host_port_cred.group('username')}:"
            f"{host_port_cred.group('password')}"
            f"@{host_port_cred.group('host')}:{host_port_cred.group('port')}"
        )

    for pattern in (_IPV4_PORT_RE, _IPV6_PORT_RE):
        match = pattern.search(line)
        if match is not None:
            return f"{scheme}://{match.group('host')}:{match.group('port')}"

    for token in re.split(r"[\s,;|]+", line):
        match = _HOSTNAME_PORT_RE.match(token)
        if match is not None:
            return f"{scheme}://{match.group('host')}:{match.group('port')}"
    return None


def _line_scheme_hint(line: str) -> str | None:
    """Detect a protocol word next to a bare endpoint, e.g. ``socks5 1.2.3.4:1080``."""
    without_endpoint = _IPV4_PORT_RE.sub(" ", line)
    match = _SCHEME_TOKEN_RE.search(without_endpoint)
    if match is None:
        return None
    scheme = match.group(1).lower()
    return _SCHEME_ALIASES.get(scheme, scheme)


def _extract_json_document_candidates(
    content: str,
    default_scheme: str | None,
) -> list[str | None] | None:
    """Handle API-style sources that return one JSON document (e.g. geonode)."""
    stripped = content.lstrip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None

    objects: list[dict[str, Any]] = []
    _collect_json_proxy_objects(payload, objects, depth=0)
    if not objects:
        return None
    return [_candidate_from_json_object(item, default_scheme) for item in objects]


def _collect_json_proxy_objects(node: Any, found: list[dict[str, Any]], depth: int) -> None:
    if depth > 4:
        return
    if isinstance(node, dict):
        if "port" in node and any(key in node for key in _JSON_HOST_KEYS):
            found.append(node)
            return
        for value in node.values():
            if isinstance(value, dict | list):
                _collect_json_proxy_objects(value, found, depth + 1)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict | list):
                _collect_json_proxy_objects(item, found, depth + 1)


def _candidate_from_json_object(
    payload: dict[str, Any],
    default_scheme: str | None,
) -> str | None:
    host = next((payload[key] for key in _JSON_HOST_KEYS if payload.get(key)), None)
    port = payload.get("port")
    if host is None or port is None:
        return None

    scheme: str | None = None
    for key in _JSON_SCHEME_KEYS:
        value = payload.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, str):
            normalized = _SCHEME_ALIASES.get(value.strip().lower(), value.strip().lower())
            if normalized in _DIRECT_SCHEMES:
                scheme = normalized
                break
    scheme = scheme or default_scheme
    if scheme is None:
        return None

    host_text = str(host).strip()
    if ":" in host_text and not host_text.startswith("["):
        host_text = f"[{host_text}]"
    return f"{scheme}://{host_text}:{str(port).strip()}"


def _build_public_proxy(candidate: str, *, source: str) -> ProxyEndpoint | None:
    """Parse a candidate URL and drop endpoints that can never be public proxies."""
    try:
        proxy = parse_proxy_url(candidate, source=source)
    except ProxyUrlParseError:
        return None
    if not _is_public_host(proxy.host):
        return None
    return proxy


def _is_public_host(host: str) -> bool:
    normalized = host.strip().strip("[]")
    try:
        address = ip_address(normalized)
    except ValueError:
        # Not an IP literal. A dotted-quad lookalike such as 999.1.1.1 is junk,
        # and local-only names (localhost, *.local, *.internal, trailing-dot
        # variants) must never become pool proxies.
        if re.fullmatch(r"[\d.]+", normalized):
            return False
        return not is_private_host_literal(normalized)
    if _is_documentation_address(str(address)):
        return True
    return not is_private_host_literal(str(address))


def _is_documentation_address(address: str) -> bool:
    # TEST-NET ranges are flagged private by ipaddress but are harmless and are
    # what examples/tests use; real lists do not contain them.
    return address.startswith(("192.0.2.", "198.51.100.", "203.0.113."))


def _default_scheme(file_type: ProxyListFileType) -> str | None:
    if file_type in {"http", "https", "socks4", "socks5"}:
        return file_type
    return "http"


def _parse_clash_or_text(
    content: str,
    *,
    source: str,
    fallback_default_scheme: str | None,
) -> SubscriptionParseResult:
    clash_result = _try_parse_clash(content, source=source)
    if clash_result is not None:
        return clash_result
    return _parse_uri_subscription_text(
        content,
        source=source,
        detected_format="plain_text",
        default_scheme=fallback_default_scheme,
    )


def _try_parse_clash(content: str, *, source: str) -> SubscriptionParseResult | None:
    # YAML-parsing a multi-megabyte ip:port list is slow and pointless.
    if "proxies:" not in content:
        return None
    try:
        payload = yaml.safe_load(content)
    except yaml.YAMLError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("proxies"), list):
        return None

    entries: list[ParsedSubscriptionEntry] = []
    fetched_count = 0
    invalid_count = 0
    for node in payload["proxies"]:
        if not isinstance(node, dict):
            continue
        fetched_count += 1
        entry = _parse_clash_node(node, source=source)
        if entry is None:
            invalid_count += 1
            continue
        entries.append(entry)

    return SubscriptionParseResult(
        detected_format="clash_yaml",
        entries=entries,
        fetched_count=fetched_count,
        invalid_count=invalid_count,
    )


def _parse_clash_node(node: dict[object, object], *, source: str) -> ParsedSubscriptionEntry | None:
    node_type = str(node.get("type", "")).lower()
    if node_type in _CLASH_DIRECT_TYPES:
        server = node.get("server")
        port = node.get("port")
        if server is None or port is None:
            return None

        username = node.get("username") or node.get("user")
        password = node.get("password") or node.get("pass")
        credential_prefix = ""
        if username is not None:
            credential_prefix = str(username)
            if password is not None:
                credential_prefix = f"{credential_prefix}:{password}"
            credential_prefix = f"{credential_prefix}@"

        try:
            parsed_port = int(str(port))
        except (TypeError, ValueError):
            return None
        server_text = str(server).strip()
        if ":" in server_text and not server_text.startswith("["):
            server_text = f"[{server_text}]"
        proxy = _build_public_proxy(
            f"{node_type}://{credential_prefix}{server_text}:{parsed_port}",
            source=source,
        )
        if proxy is None:
            return None
        return ParsedSubscriptionEntry(protocol=node_type, connection_mode="direct", proxy=proxy)

    if node_type in _CLASH_ADAPTER_TYPES:
        return ParsedSubscriptionEntry(
            protocol=_normalize_protocol(node_type),
            connection_mode="core_adapter",
        )

    if node_type:
        return ParsedSubscriptionEntry(protocol=node_type, connection_mode="unsupported")
    return None


def _entries_from_candidates(
    candidates: list[str | None],
    *,
    source: str,
    detected_format: SubscriptionDetectedFormat,
) -> SubscriptionParseResult:
    entries: list[ParsedSubscriptionEntry] = []
    invalid_count = 0
    for candidate in candidates:
        if candidate is None:
            invalid_count += 1
            continue
        proxy = _build_public_proxy(candidate, source=source)
        if proxy is None:
            invalid_count += 1
            continue
        entries.append(
            ParsedSubscriptionEntry(
                protocol=proxy.scheme,
                connection_mode="direct",
                proxy=proxy,
            )
        )
    return SubscriptionParseResult(
        detected_format=detected_format,
        entries=entries,
        fetched_count=len(candidates),
        invalid_count=invalid_count,
    )


def _parse_uri_subscription_text(
    content: str,
    *,
    source: str,
    detected_format: SubscriptionDetectedFormat,
    default_scheme: str | None,
) -> SubscriptionParseResult:
    entries: list[ParsedSubscriptionEntry] = []
    fetched_count = 0
    invalid_count = 0

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "//")):
            continue

        fetched_count += 1
        entry = _parse_subscription_line(line, source=source, default_scheme=default_scheme)
        if entry is None:
            invalid_count += 1
            continue
        entries.append(entry)

    return SubscriptionParseResult(
        detected_format=detected_format,
        entries=entries,
        fetched_count=fetched_count,
        invalid_count=invalid_count,
    )


def _parse_subscription_line(
    line: str,
    *,
    source: str,
    default_scheme: str | None,
) -> ParsedSubscriptionEntry | None:
    candidate = (
        None
        if _ADAPTER_URI_RE.match(line)
        else _extract_candidate(line, default_scheme=default_scheme)
    )
    if candidate is not None:
        proxy = _build_public_proxy(candidate, source=source)
        if proxy is None:
            return None
        return ParsedSubscriptionEntry(
            protocol=proxy.scheme,
            connection_mode="direct",
            proxy=proxy,
        )

    parsed = urlparse(line)
    scheme = parsed.scheme.casefold()
    if scheme in _DIRECT_SCHEMES:
        # Credentials containing "@" defeat the regex extractor above, so the
        # line falls through to here; it still must pass the public-host filter.
        proxy = _build_public_proxy(line, source=source)
        if proxy is None:
            return None
        return ParsedSubscriptionEntry(protocol=proxy.scheme, connection_mode="direct", proxy=proxy)

    if scheme in _ADAPTER_SCHEMES:
        return _parse_adapter_entry(line, scheme)

    return None


def _parse_adapter_entry(line: str, scheme: str) -> ParsedSubscriptionEntry | None:
    protocol = _normalize_protocol(scheme)
    if scheme == "vmess":
        decoded_payload = _decode_vmess_payload(line)
        if decoded_payload is None:
            return None
        return ParsedSubscriptionEntry(protocol=protocol, connection_mode="core_adapter")

    if scheme == "ssr":
        decoded_text = _decode_ssr_payload(line)
        if decoded_text is None:
            return None
        return ParsedSubscriptionEntry(protocol=protocol, connection_mode="core_adapter")

    parsed = urlparse(line)
    if parsed.hostname is None and "@" not in parsed.netloc:
        return None
    return ParsedSubscriptionEntry(protocol=protocol, connection_mode="core_adapter")


def _looks_like_uri_subscription(content: str) -> bool:
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "//")):
            continue
        parsed = urlparse(line)
        if parsed.scheme.casefold() in _DIRECT_SCHEMES | _ADAPTER_SCHEMES:
            return True
    return False


def _maybe_decode_base64_text(content: str) -> str | None:
    stripped = "".join(content.split())
    if not stripped or len(stripped) < 16 or not _BASE64_CHARS_RE.fullmatch(stripped):
        return None

    candidates = [stripped]
    if "-" in stripped or "_" in stripped:
        candidates.append(stripped.replace("-", "+").replace("_", "/"))

    for candidate in candidates:
        padded = _pad_base64(candidate)
        try:
            decoded = base64.b64decode(padded, validate=True)
        except (ValueError, binascii.Error):
            continue
        try:
            text = decoded.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if _looks_like_uri_subscription(text) or "proxies:" in text:
            return text
    return None


def _decode_vmess_payload(line: str) -> dict[str, object] | None:
    payload = line.partition("://")[2].strip()
    try:
        decoded = base64.b64decode(_pad_base64(payload)).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    try:
        parsed = json.loads(decoded)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _decode_ssr_payload(line: str) -> str | None:
    payload = line.partition("://")[2].strip()
    try:
        decoded = base64.urlsafe_b64decode(_pad_base64(payload)).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    return decoded or None


def _pad_base64(value: str) -> str:
    remainder = len(value) % 4
    if remainder == 0:
        return value
    return value + ("=" * (4 - remainder))


def _normalize_protocol(protocol: str) -> str:
    if protocol == "hy2":
        return "hysteria2"
    return protocol
