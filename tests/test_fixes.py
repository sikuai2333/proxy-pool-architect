"""Regression tests for the muse-fix review round.

Network-facing behaviour is exercised against throwaway servers bound to
127.0.0.1, so nothing here leaves the machine.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.gateway.proxy_gateway import ProxyGateway
from app.models.proxy import ProxyEndpoint, ProxyFilters
from app.providers.clash_subscription_provider import ClashSubscriptionProvider
from app.providers.manager import ProviderManager
from app.providers.source_catalog import load_source_catalog
from app.providers.static_provider import StaticProvider
from app.providers.url_list_provider import UrlListProvider
from app.services.auth_service import LoginThrottle
from app.services.cooldown_service import CooldownService
from app.services.fetch_service import FetchService
from app.services.scoring_service import clamp_score
from app.storage.sqlite_store import SQLiteStore
from app.utils import github_mirror
from app.utils.proxy_text import extract_proxies_from_text
from app.utils.safe_fetch import SafeFetchError, fetch_text
from app.validators.anonymity import AnonymityValidator
from app.validators.connectivity import ConnectivityValidator

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def make_proxy(
    host: str = "1.2.3.4",
    port: int = 8080,
    scheme: str = "http",
    **extra: object,
) -> ProxyEndpoint:
    return ProxyEndpoint(
        id=f"{scheme}-{host}-{port}",
        scheme=scheme,  # type: ignore[arg-type]
        host=host,
        port=port,
        source="test",
        **extra,  # type: ignore[arg-type]
    )


async def _serve(handler: Handler) -> tuple[asyncio.Server, int]:
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _http_response(body: bytes, status: str = "200 OK") -> bytes:
    return (
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body


async def _read_head(reader: asyncio.StreamReader) -> list[str]:
    raw = await reader.readuntil(b"\r\n\r\n")
    return raw.decode("latin-1").split("\r\n")


def _echo_proxy(extra_headers: dict[str, str] | None = None, body: bytes | None = None) -> Handler:
    """A fake forward HTTP proxy that answers like httpbin's /get itself."""

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines = await _read_head(reader)
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip()] = value.strip()
        headers.update(extra_headers or {})
        payload = body or json.dumps({"headers": headers, "origin": "198.51.100.7"}).encode()
        writer.write(_http_response(payload))
        await writer.drain()
        writer.close()

    return handler


# ── parser: real-world list formats ────────────────────────────────────────


@pytest.mark.parametrize(
    ("content", "file_type", "expected"),
    [
        (
            "8.8.8.8:1080\n8.8.4.4:1080\n",
            "socks5",
            {"socks5://8.8.8.8:1080", "socks5://8.8.4.4:1080"},
        ),
        ("8.8.8.8:4145", "socks4", {"socks4://8.8.8.8:4145"}),
        ("socks5://8.8.8.8:1080", "http", {"socks5://8.8.8.8:1080"}),
        ("8.8.8.8:80:United States\n", "http", {"http://8.8.8.8:80"}),
        ("8.8.8.8 3128\n8.8.4.4\t8080\n", "all", {"http://8.8.8.8:3128", "http://8.8.4.4:8080"}),
        ("<tr><td>8.8.8.8</td><td>3128</td></tr>", "all", {"http://8.8.8.8:3128"}),
        (
            '{"host": "8.8.8.8", "port": 3128, "type": "https"}\n'
            '{"host": "8.8.4.4", "port": 1080, "type": "socks5"}\n',
            "all",
            {"https://8.8.8.8:3128", "socks5://8.8.4.4:1080"},
        ),
        (
            json.dumps({"data": [{"ip": "8.8.8.8", "port": "4145", "protocols": ["socks4"]}]}),
            "all",
            {"socks4://8.8.8.8:4145"},
        ),
        ("error code: 1015\n8.8.8.8:1080\n", "socks5", {"socks5://8.8.8.8:1080"}),
        ("8.8.8.8:80\n8.8.8.8:80\n", "http", {"http://8.8.8.8:80"}),
    ],
)
def test_parser_handles_real_list_formats(content: str, file_type: str, expected: set[str]) -> None:
    result = extract_proxies_from_text(content, file_type=file_type, source="t")  # type: ignore[arg-type]
    assert {f"{p.scheme}://{p.host}:{p.port}" for p in result.proxies} == expected


def test_parser_drops_private_and_invalid_addresses() -> None:
    content = (
        "127.0.0.1:8080\n10.0.0.5:3128\n192.168.1.1:80\n0.0.0.0:80\n8.8.8.8:99999\n8.8.8.8:80\n"
    )
    result = extract_proxies_from_text(content, file_type="http", source="t")
    assert [p.host for p in result.proxies] == ["8.8.8.8"]
    assert result.invalid_count >= 4


# ── source catalog ─────────────────────────────────────────────────────────


def test_shipped_source_catalog_is_valid_and_wired_in() -> None:
    sources = load_source_catalog("config/github_proxy_sources.yaml")
    assert len(sources) >= 20
    assert len({source.url for source in sources}) == len(sources)
    assert {s.file_type for s in sources} <= {"http", "https", "socks4", "socks5", "all"}
    assert {s.type for s in sources} == {"url_list", "clash"}

    off = ProviderManager.from_settings(Settings(_env_file=None))  # type: ignore[call-arg]
    on = ProviderManager.from_settings(
        Settings(_env_file=None, provider_source_catalog_enabled=True)  # type: ignore[call-arg]
    )
    assert len(on.providers) - len(off.providers) == len(sources)
    custom = {provider.name: provider for provider in on.providers}
    assert isinstance(custom["thordata-clash"], ClashSubscriptionProvider)
    assert isinstance(custom["thespeedx-http"], UrlListProvider)
    assert sum(isinstance(p, ClashSubscriptionProvider) for p in on.providers) == sum(
        s.type == "clash" for s in sources
    )


def test_source_catalog_supports_clash_subscriptions(tmp_path: Path) -> None:
    catalog = tmp_path / "sources.yaml"
    catalog.write_text(
        "sources:\n"
        "  - name: demo-list\n"
        "    url: https://example.test/http.txt\n"
        "    file_type: http\n"
        "  - name: demo-clash\n"
        "    type: clash\n"
        "    url: https://example.test/clash.yaml\n",
        encoding="utf-8",
    )
    sources = load_source_catalog(str(catalog))
    assert [source.type for source in sources] == ["url_list", "clash"]

    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        provider_source_catalog_enabled=True,
        provider_source_catalog_file=str(catalog),
        provider_static_enabled=False,
        provider_source_max_proxies=1234,
    )
    providers = {
        provider.name: provider for provider in ProviderManager.from_settings(settings).providers
    }
    assert isinstance(providers["demo-list"], UrlListProvider)
    clash = providers["demo-clash"]
    assert isinstance(clash, ClashSubscriptionProvider)
    assert clash.enabled is True
    assert clash._max_proxies == 1234


def test_comma_separated_env_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROVIDER_URL_LIST_URLS", "https://a.test/1.txt, https://b.test/2.txt")
    monkeypatch.setenv("PROVIDER_STATIC_PROXIES", '["http://8.8.8.8:80"]')
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.provider_url_list_urls == ["https://a.test/1.txt", "https://b.test/2.txt"]
    assert settings.provider_static_proxies == ["http://8.8.8.8:80"]


# ── storage ────────────────────────────────────────────────────────────────


def test_refetch_does_not_reset_validated_proxies() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        await store.add_proxy("elite", make_proxy(host="8.8.8.8", port=80, score=95))
        provider = StaticProvider(["http://8.8.8.8:80", "http://8.8.4.4:80"])
        service = FetchService(ProviderManager([provider]), store)

        report = await service.fetch_to_raw_pool_with_report()

        assert report.new_count == 1
        assert await store.find_proxy_pool("http-8.8.8.8-80") == "elite"
        kept = await store.get_proxy("http-8.8.8.8-80")
        assert kept is not None and kept.score == 95
        assert await store.find_proxy_pool("http-8.8.4.4-80") == "raw"
        await store.close()

    asyncio.run(run())


def test_legacy_database_is_migrated(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    proxy = make_proxy(
        host="8.8.8.8", port=80, last_checked_at="2026-01-01T00:00:00+00:00", latency_ms=120
    )
    legacy = sqlite3.connect(db_path)
    legacy.executescript(
        """
        CREATE TABLE proxies (
            id TEXT PRIMARY KEY, pool TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0,
            scheme TEXT, anonymity TEXT, source TEXT, country TEXT, payload TEXT NOT NULL
        );
        CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires_at REAL);
        """
    )
    legacy.execute(
        "INSERT INTO proxies VALUES (?, 'checked', 60, 'http', NULL, 'test', NULL, ?)",
        (proxy.id, proxy.model_dump_json()),
    )
    legacy.commit()
    legacy.close()

    async def run() -> None:
        store = SQLiteStore(str(db_path))
        stale = await store.list_stale_validated("2026-06-01T00:00:00+00:00")
        assert [p.id for p in stale] == [proxy.id]
        average_latency, _, _ = await store.aggregate_quality()
        assert average_latency == 120
        await store.close()

    asyncio.run(run())


def test_cooldown_release_is_not_starved_by_unexpired_entries() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        for index in range(5):
            await store.add_proxy(
                "cooldown",
                make_proxy(
                    host=f"8.8.8.{index}", score=90, cooldown_until="2999-01-01T00:00:00+00:00"
                ),
            )
        await store.add_proxy(
            "cooldown",
            make_proxy(host="9.9.9.9", score=1, cooldown_until="2000-01-01T00:00:00+00:00"),
        )

        released = await CooldownService(store).release_expired(limit=2)

        assert [p.host for p in released] == ["9.9.9.9"]
        assert await store.find_proxy_pool("http-9.9.9.9-8080") == "raw"
        await store.close()

    asyncio.run(run())


def test_query_filter_applies_before_pagination() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        for index in range(30):
            await store.add_proxy("checked", make_proxy(host=f"8.8.8.{index}", score=50 + index))
        await store.add_proxy("checked", make_proxy(host="9.9.9.9", score=1))

        proxies, total = await store.list_filtered_proxies(
            pool="checked", filters=ProxyFilters(query="9.9.9"), limit=10, offset=0
        )

        assert [p.host for p in proxies] == ["9.9.9.9"]
        assert total == 1
        await store.close()

    asyncio.run(run())


def test_best_proxy_rotates_between_equally_good_proxies() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        for index in range(5):
            await store.add_proxy("elite", make_proxy(host=f"8.8.8.{index}", score=100))
        await store.add_proxy("raw", make_proxy(host="9.9.9.9", score=100))
        seen = set()
        for _ in range(60):
            best = await store.get_best_proxy()
            assert best is not None
            seen.add(best.host)
        assert len(seen) > 1
        assert "9.9.9.9" not in seen
        await store.close()

    asyncio.run(run())


def test_purge_dead_and_score_clamp() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "dead", make_proxy(host="8.8.8.8", last_checked_at="2020-01-01T00:00:00+00:00")
        )
        await store.add_proxy(
            "dead", make_proxy(host="8.8.4.4", last_checked_at="2999-01-01T00:00:00+00:00")
        )
        assert await store.purge_dead("2026-01-01T00:00:00+00:00") == 1
        assert (await store.count_by_pool())["dead"] == 1
        await store.close()

    asyncio.run(run())
    assert clamp_score(5000) == 100
    assert clamp_score(-40) == 0


# ── safe fetch / mirrors ───────────────────────────────────────────────────


def test_fetch_text_blocks_private_targets_and_redirects() -> None:
    async def run() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "93.184.216.34":
                return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
            return httpx.Response(200, text="should never be fetched")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(SafeFetchError):
                await fetch_text(client, "http://169.254.169.254/latest", block_private=True)
            with pytest.raises(SafeFetchError):
                await fetch_text(client, "http://93.184.216.34/list.txt", block_private=True)
            with pytest.raises(SafeFetchError):
                await fetch_text(client, "file:///etc/passwd", block_private=True)

    asyncio.run(run())


def test_fetch_text_enforces_size_limit() -> None:
    async def run() -> None:
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 5000))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(SafeFetchError):
                await fetch_text(client, "http://93.184.216.34/big.txt", max_bytes=1000)

    asyncio.run(run())


def test_github_mirror_prefers_last_working_mirror() -> None:
    url = "https://raw.githubusercontent.com/o/r/main/f.txt"
    github_mirror.reset_preferred_mirror()
    urls = github_mirror.build_mirror_urls(url)
    assert urls[0] == url
    assert len(urls) > 2
    github_mirror.remember_working_url(url, urls[2])
    assert github_mirror.build_mirror_urls(url)[0] == urls[2]
    github_mirror.reset_preferred_mirror()
    assert github_mirror.build_mirror_urls("https://example.com/f.txt") == [
        "https://example.com/f.txt"
    ]


# ── validators against local fake proxies ──────────────────────────────────


def test_validators_classify_fake_http_proxies() -> None:
    async def run() -> None:
        real_ip = "203.0.113.50"
        cases: list[tuple[Handler, str | None]] = [
            (_echo_proxy(), "elite"),
            (_echo_proxy({"Via": "1.1 squid"}), "anonymous"),
            (_echo_proxy({"Via": "1.1 squid", "X-Forwarded-For": real_ip}), "transparent"),
            (_echo_proxy({"X-Weird-Client": real_ip}), "transparent"),
            (_echo_proxy({"X-Forwarded-For": "198.51.100.7"}), "anonymous"),
            (_echo_proxy(body=b"<html>router login</html>"), None),
        ]
        for handler, expected in cases:
            server, port = await _serve(handler)
            proxy = make_proxy(host="127.0.0.1", port=port)
            anonymity = AnonymityValidator(
                "http://echo.invalid/get", timeout_seconds=3, original_ips=[real_ip]
            )
            connectivity = ConnectivityValidator(
                "http://echo.invalid/ip", timeout_seconds=3, expect_text="origin"
            )
            a_result = await anonymity.validate(proxy)
            c_result = await connectivity.validate(proxy)
            server.close()
            await server.wait_closed()
            if expected is None:
                assert a_result.ok is False
                assert c_result.ok is False and c_result.error == "unexpected_response"
            else:
                assert a_result.ok is True and a_result.anonymity == expected
                assert c_result.ok is True

        # Without a known real IP a forwarded-for header is treated as a leak.
        server, port = await _serve(_echo_proxy({"X-Forwarded-For": "198.51.100.7"}))
        unknown = await AnonymityValidator("http://echo.invalid/get", timeout_seconds=3).validate(
            make_proxy(host="127.0.0.1", port=port)
        )
        server.close()
        await server.wait_closed()
        assert unknown.anonymity == "transparent"

    asyncio.run(run())


def test_connectivity_validator_speaks_socks4() -> None:
    async def run() -> None:
        seen: dict[str, object] = {}

        async def socks4(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            head = await reader.readexactly(8)
            seen["version"], seen["command"] = head[0], head[1]
            seen["port"] = int.from_bytes(head[2:4], "big")
            await reader.readuntil(b"\x00")  # user id
            if head[4:7] == b"\x00\x00\x00":
                seen["domain"] = (await reader.readuntil(b"\x00"))[:-1].decode()
            writer.write(b"\x00\x5a" + b"\x00" * 6)
            await _read_head(reader)
            writer.write(_http_response(b'{"origin": "198.51.100.7"}'))
            await writer.drain()
            writer.close()

        async def rejecting(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readexactly(8)
            writer.write(b"\x00\x5b" + b"\x00" * 6)
            await writer.drain()
            writer.close()

        validator = ConnectivityValidator(
            "http://echo.invalid/ip", timeout_seconds=3, expect_text="origin"
        )
        server, port = await _serve(socks4)
        ok = await validator.validate(make_proxy(host="127.0.0.1", port=port, scheme="socks4"))
        server.close()
        await server.wait_closed()
        assert ok.ok is True and ok.status_code == 200
        assert seen == {"version": 4, "command": 1, "port": 80, "domain": "echo.invalid"}

        server, port = await _serve(rejecting)
        bad = await validator.validate(make_proxy(host="127.0.0.1", port=port, scheme="socks4"))
        server.close()
        await server.wait_closed()
        assert bad.ok is False and bad.error == "socks4_rejected_0x5b"

        socks_anonymity = await AnonymityValidator("http://echo.invalid/get").validate(
            make_proxy(host="127.0.0.1", port=1, scheme="socks5")
        )
        assert socks_anonymity.anonymity == "elite"

    asyncio.run(run())


def test_validator_enforces_overall_deadline_on_slow_proxy() -> None:
    async def run() -> None:
        async def tarpit(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await _read_head(reader)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n")
            try:
                for _ in range(40):
                    writer.write(b"x")
                    await writer.drain()
                    await asyncio.sleep(0.1)
            except OSError:
                pass
            writer.close()

        server, port = await _serve(tarpit)
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await ConnectivityValidator(
            "http://echo.invalid/ip", timeout_seconds=0.5
        ).validate(make_proxy(host="127.0.0.1", port=port))
        elapsed = loop.time() - started
        server.close()
        await server.wait_closed()
        assert result.ok is False and result.error == "timeout"
        assert elapsed < 2

    asyncio.run(run())


# ── gateway ────────────────────────────────────────────────────────────────


async def _gateway_connect(port: int, extra: str = "") -> tuple[bytes, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        f"CONNECT target.invalid:443 HTTP/1.1\r\nHost: target.invalid:443\r\n{extra}\r\n".encode()
    )
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    payload = b""
    if b" 200 " in head.split(b"\r\n", 1)[0]:
        writer.write(b"ping")
        await writer.drain()
        payload = await asyncio.wait_for(reader.read(100), timeout=5)
    writer.close()
    return head, payload


def test_gateway_only_uses_validated_proxies_and_relays() -> None:
    async def run() -> None:
        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            lines = await _read_head(reader)
            assert lines[0].startswith("CONNECT target.invalid:443")
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            data = await reader.read(100)
            writer.write(b"pong:" + data)
            await writer.drain()
            writer.close()

        server, upstream_port = await _serve(upstream)
        store = SQLiteStore(":memory:")
        gateway = ProxyGateway(store, host="127.0.0.1", port=0)
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        # Only raw/dead proxies: nothing may be selected, whatever the strategy.
        await store.add_proxy("raw", make_proxy(host="127.0.0.1", port=upstream_port, score=100))
        for strategy in ("best", "random", "rotate"):
            head, _ = await _gateway_connect(gateway_port, f"X-Proxy-Strategy: {strategy}\r\n")
            assert head.startswith(b"HTTP/1.1 503"), (strategy, head)

        await store.move_proxy("raw", "elite", f"http-127.0.0.1-{upstream_port}")
        for strategy in ("best", "random", "rotate"):
            head, payload = await _gateway_connect(
                gateway_port, f"X-Proxy-Strategy: {strategy}\r\n"
            )
            assert head.startswith(b"HTTP/1.1 200"), (strategy, head)
            assert payload == b"pong:ping"

        await gateway.stop()
        server.close()
        await server.wait_closed()
        await store.close()

    asyncio.run(run())


def test_gateway_socks5_upstream_with_credentials() -> None:
    async def run() -> None:
        seen: dict[str, bytes] = {}

        async def socks5(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            greeting = await reader.readexactly(2)
            methods = await reader.readexactly(greeting[1])
            assert 0x02 in methods
            writer.write(b"\x05\x02")
            auth = await reader.readexactly(2)
            seen["user"] = await reader.readexactly(auth[1])
            seen["password"] = await reader.readexactly((await reader.readexactly(1))[0])
            writer.write(b"\x01\x00")
            request = await reader.readexactly(5)
            seen["host"] = await reader.readexactly(request[4])
            await reader.readexactly(2)
            writer.write(b"\x05\x00\x00\x01" + b"\x00" * 6)
            data = await reader.read(100)
            writer.write(b"pong:" + data)
            await writer.drain()
            writer.close()

        server, upstream_port = await _serve(socks5)
        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "elite",
            make_proxy(
                host="127.0.0.1", port=upstream_port, scheme="socks5", username="u", password="p"
            ),
        )
        gateway = ProxyGateway(store, host="127.0.0.1", port=0)
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        head, payload = await _gateway_connect(gateway_port)

        assert head.startswith(b"HTTP/1.1 200"), head
        assert payload == b"pong:ping"
        assert seen == {"user": b"u", "password": b"p", "host": b"target.invalid"}
        await gateway.stop()
        server.close()
        await server.wait_closed()
        await store.close()

    asyncio.run(run())


# ── auth ───────────────────────────────────────────────────────────────────


def test_login_throttle_locks_after_repeated_failures() -> None:
    throttle = LoginThrottle(max_failures=3, lock_seconds=60)
    for _ in range(3):
        assert throttle.retry_after("10.0.0.1") == 0
        throttle.record_failure("10.0.0.1")
    assert throttle.retry_after("10.0.0.1") > 0
    assert throttle.retry_after("10.0.0.2") == 0
    throttle.record_success("10.0.0.1")
    assert throttle.retry_after("10.0.0.1") == 0
