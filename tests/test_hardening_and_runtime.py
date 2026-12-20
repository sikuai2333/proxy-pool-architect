"""Regression tests for the pre-deployment security review and runtime config."""

from __future__ import annotations

import asyncio
import base64
import json
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.gateway.proxy_gateway import ProxyGateway
from app.main import create_app
from app.models.proxy import ProxyEndpoint
from app.providers.manager import ProviderManager
from app.services.auth_service import load_runtime_auth
from app.services.rule_service import ProxyRuleSet
from app.storage.sqlite_store import SQLiteStore
from app.utils.proxy_text import extract_proxies_from_text, parse_subscription_content
from app.validators.anonymity import AnonymityValidator
from tests.helpers import admin_client, install_admin, persist_admin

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


async def _read_head(reader: asyncio.StreamReader) -> list[str]:
    raw = await reader.readuntil(b"\r\n\r\n")
    return raw.decode("latin-1").split("\r\n")


async def _gateway_exchange(port: int, target: str, extra: str = "") -> tuple[bytes, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{extra}\r\n".encode()
    )
    await writer.drain()
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    except asyncio.IncompleteReadError as exc:
        head = exc.partial
    payload = b""
    if b" 200 " in head.split(b"\r\n", 1)[0]:
        writer.write(b"ping")
        await writer.drain()
        payload = await asyncio.wait_for(reader.read(100), timeout=5)
    writer.close()
    return head, payload


def make_client() -> tuple[TestClient, SQLiteStore]:
    app = create_app()
    store = SQLiteStore(tempfile.mktemp(suffix=".db"))
    app.state.store = store
    return admin_client(app), store


def restore_settings(snapshot: Settings) -> None:
    settings = get_settings()
    for field, value in snapshot.model_dump().items():
        setattr(settings, field, value)


# ── proxy parsing: private hosts and subscriptions ─────────────────────────


def test_clash_and_uri_subscriptions_drop_private_hosts() -> None:
    clash = (
        "proxies:\n"
        "  - {name: a, type: http, server: 127.0.0.1, port: 6379}\n"
        "  - {name: b, type: http, server: localhost, port: 8080}\n"
        "  - {name: c, type: socks5, server: 8.8.8.8, port: 1080}\n"
    )
    clash_result = parse_subscription_content(clash, file_type="clash", source="t")
    assert [(p.scheme, p.host, p.port) for p in clash_result.proxies] == [
        ("socks5", "8.8.8.8", 1080)
    ]
    assert clash_result.invalid_count == 2

    lines = (
        "http://user:p@ss@localhost:8080\n"
        "http://user:p@ss@8.8.8.8:8080\n"
        "socks5://10.0.0.1:1080\n"
    )
    uri_result = parse_subscription_content(lines, file_type="auto", source="t")
    assert [(p.scheme, p.host) for p in uri_result.proxies] == [("http", "8.8.8.8")]


def test_public_host_filter_rejects_local_only_hostnames() -> None:
    content = (
        "printer.local:8080\n"
        "foo.localhost:8080\n"
        "foo.internal:8080\n"
        "printer.local.:8080\n"
        "example.com:8080\n"
    )
    result = extract_proxies_from_text(content, file_type="http", source="t")
    assert [p.host for p in result.proxies] == ["example.com"]
    assert result.invalid_count == 4


def test_plain_list_import_parses_json_documents() -> None:
    payload = json.dumps(
        [{"ip": "8.8.8.8", "port": 8080, "protocols": ["socks5"]}]
    )
    result = parse_subscription_content(payload, file_type="all", source="t")
    assert [(p.scheme, p.host, p.port) for p in result.proxies] == [
        ("socks5", "8.8.8.8", 8080)
    ]
    nested = json.dumps({"data": [{"host": "8.8.4.4", "port": 3128, "type": "http"}]})
    nested_result = parse_subscription_content(nested, file_type="all", source="t")
    assert [(p.host, p.port) for p in nested_result.proxies] == [("8.8.4.4", 3128)]


# ── providers: duplicate names are renamed, not dropped ────────────────────


def test_duplicate_provider_names_are_renamed_not_dropped(tmp_path: Path) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        provider_url_lists_enabled=True,
        provider_url_list_urls=[
            "https://example.com/a.txt",
            "https://example.com/b.txt",
        ],
    )
    names = [p.name for p in ProviderManager.from_settings(settings).providers]
    assert len(names) == len(set(names))
    assert len([name for name in names if name.startswith("example-com")]) == 2

    config_file = tmp_path / "providers.yaml"
    config_file.write_text(
        """
providers:
  - type: url_list
    options:
      urls: ["https://example.com/a.txt"]
  - type: url_list
    options:
      urls: ["https://example.com/b.txt"]
  - type: static
    options:
      proxies: ["http://8.8.8.8:80"]
  - type: static
    options:
      proxies: ["http://8.8.4.4:80"]
""",
        encoding="utf-8",
    )
    file_settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        provider_config_file=str(config_file),
        provider_static_proxies=[],
    )
    file_names = [p.name for p in ProviderManager.from_settings(file_settings).providers]
    assert len(file_names) == 4
    assert len(set(file_names)) == 4


# ── settings endpoint bounds ───────────────────────────────────────────────


def test_settings_endpoint_clamps_out_of_range_runtime_values() -> None:
    client, _ = make_client()
    settings = get_settings()
    original = settings.model_copy(deep=True)
    try:
        settings.fetch_interval_seconds = 1
        settings.validate_interval_seconds = 1
        settings.validate_timeout_seconds = 0.1
        settings.validate_concurrency = 9999
        settings.min_elite_score = 999
        response = client.get("/api/settings")
        assert response.status_code == 200
        payload = response.json()
        assert payload["fetch_interval_seconds"] == 60
        assert payload["validate_interval_seconds"] == 30
        assert payload["validate_timeout_seconds"] == 1.0
        assert payload["validate_concurrency"] == 500
        assert payload["min_elite_score"] == 100
    finally:
        restore_settings(original)


# ── health ─────────────────────────────────────────────────────────────────


def test_health_returns_503_when_database_ping_fails() -> None:
    app = create_app()
    client = TestClient(app)

    async def failing_ping() -> bool:
        return False

    app.state.store.ping = failing_ping  # type: ignore[method-assign]
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"status": "error"}


# ── auth throttle on Basic ─────────────────────────────────────────────────


def test_basic_auth_is_throttled_after_repeated_failures() -> None:
    app = create_app()
    install_admin(app)
    client = TestClient(app)
    for _ in range(5):
        response = client.get("/api/stats", auth=("admin", "wrong-password"))
        assert response.status_code == 401
    locked = client.get("/api/stats", auth=("admin", "test-password-2333"))
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers


# ── anonymity IP matching ──────────────────────────────────────────────────


def test_anonymity_uses_exact_ip_matching() -> None:
    async def run() -> None:
        def transport_for(origin: str) -> httpx.MockTransport:
            return httpx.MockTransport(
                lambda request: httpx.Response(200, json={"headers": {}, "origin": origin})
            )

        prefix_proxy = httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"headers": {}, "origin": "203.0.113.50"}
            )
        )
        validator = AnonymityValidator(
            test_url="http://example.test/get",
            timeout_seconds=1,
            original_ip="203.0.113.5",
            transport=prefix_proxy,
        )
        result = await validator.validate(make_proxy())
        assert result.ok is True
        assert result.anonymity == "elite"

        transparent = AnonymityValidator(
            test_url="http://example.test/get",
            timeout_seconds=1,
            original_ip="203.0.113.5",
            transport=transport_for("203.0.113.5, 198.51.100.1"),
        )
        assert (await transparent.validate(make_proxy())).anonymity == "transparent"

        v6_transparent = AnonymityValidator(
            test_url="http://example.test/get",
            timeout_seconds=1,
            original_ip="2606:4700:4700::1111",
            transport=transport_for("2606:4700:4700:0:0:0:0:1111"),
        )
        assert (await v6_transparent.validate(make_proxy())).anonymity == "transparent"

        v6_prefix = AnonymityValidator(
            test_url="http://example.test/get",
            timeout_seconds=1,
            original_ip="2606:4700:4700::1111",
            transport=transport_for("2606:4700:4700::1112"),
        )
        assert (await v6_prefix.validate(make_proxy())).anonymity == "elite"

    asyncio.run(run())


# ── gateway ────────────────────────────────────────────────────────────────


def test_gateway_keeps_ipv6_brackets_for_http_upstream() -> None:
    async def run() -> None:
        seen: dict[str, str] = {}

        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            lines = await _read_head(reader)
            seen["request"] = lines[0]
            seen["host"] = lines[1]
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            data = await reader.read(100)
            writer.write(b"pong:" + data)
            await writer.drain()
            writer.close()

        server, upstream_port = await _serve(upstream)
        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "elite", make_proxy(host="127.0.0.1", port=upstream_port, score=90)
        )
        gateway = ProxyGateway(store, host="127.0.0.1", port=0)
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        head, payload = await _gateway_exchange(
            gateway_port, "[2606:4700:4700::1111]:443"
        )
        assert head.startswith(b"HTTP/1.1 200"), head
        assert payload == b"pong:ping"
        assert seen["request"] == "CONNECT [2606:4700:4700::1111]:443 HTTP/1.1"
        assert seen["host"] == "Host: [2606:4700:4700::1111]:443"

        await gateway.stop()
        server.close()
        await server.wait_closed()
        await store.close()

    asyncio.run(run())


def test_gateway_reads_fragmented_socks5_reply_completely() -> None:
    async def run() -> None:
        async def socks5(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            greeting = await reader.readexactly(2)
            await reader.readexactly(greeting[1])
            writer.write(b"\x05\x00")
            await writer.drain()
            request = await reader.readexactly(5)
            await reader.readexactly(request[4])
            await reader.readexactly(2)
            reply = b"\x05\x00\x00\x01" + b"\x00" * 6
            writer.write(reply[:2])
            await writer.drain()
            await asyncio.sleep(0.05)
            writer.write(reply[2:])
            await writer.drain()
            data = await reader.read(100)
            writer.write(b"pong:" + data)
            await writer.drain()
            writer.close()

        server, upstream_port = await _serve(socks5)
        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "elite",
            make_proxy(host="127.0.0.1", port=upstream_port, scheme="socks5", score=90),
        )
        gateway = ProxyGateway(store, host="127.0.0.1", port=0)
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        head, payload = await _gateway_exchange(gateway_port, "target.invalid:443")
        assert head.startswith(b"HTTP/1.1 200"), head
        assert payload == b"pong:ping"

        await gateway.stop()
        server.close()
        await server.wait_closed()
        await store.close()

    asyncio.run(run())


def test_gateway_uses_ipv6_atyp_for_socks5_upstream() -> None:
    async def run() -> None:
        seen: dict[str, object] = {}

        async def socks5(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            greeting = await reader.readexactly(2)
            await reader.readexactly(greeting[1])
            writer.write(b"\x05\x00")
            await writer.drain()
            header = await reader.readexactly(4)
            seen["atyp"] = header[3]
            seen["addr"] = await reader.readexactly(16)
            await reader.readexactly(2)
            writer.write(b"\x05\x00\x00\x04" + b"\x00" * 18)
            await writer.drain()
            data = await reader.read(100)
            writer.write(b"pong:" + data)
            await writer.drain()
            writer.close()

        server, upstream_port = await _serve(socks5)
        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "elite",
            make_proxy(host="127.0.0.1", port=upstream_port, scheme="socks5", score=90),
        )
        gateway = ProxyGateway(store, host="127.0.0.1", port=0)
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        head, payload = await _gateway_exchange(
            gateway_port, "[2606:4700:4700::1111]:443"
        )
        assert head.startswith(b"HTTP/1.1 200"), head
        assert payload == b"pong:ping"
        assert seen["atyp"] == 0x04

        await gateway.stop()
        server.close()
        await server.wait_closed()
        await store.close()

    asyncio.run(run())


def test_gateway_blocks_private_targets_and_checks_auth() -> None:
    async def run() -> None:
        store = SQLiteStore(":memory:")
        gateway = ProxyGateway(
            store,
            host="127.0.0.1",
            port=0,
            username="gw",
            password="secret-pass",
        )
        await gateway.start()
        assert gateway._server is not None
        gateway_port = gateway._server.sockets[0].getsockname()[1]

        no_auth, _ = await _gateway_exchange(gateway_port, "example.com:443")
        assert no_auth.startswith(b"HTTP/1.1 407"), no_auth

        token = base64.b64encode(b"gw:secret-pass").decode()
        blocked, _ = await _gateway_exchange(
            gateway_port,
            "127.0.0.1:80",
            f"Proxy-Authorization: Basic {token}\r\n",
        )
        assert blocked.startswith(b"HTTP/1.1 403"), blocked

        allowed, _ = await _gateway_exchange(
            gateway_port,
            "example.com:443",
            f"Proxy-Authorization: Basic {token}\r\n",
        )
        assert allowed.startswith(b"HTTP/1.1 503"), allowed

        await gateway.stop()
        await store.close()

    asyncio.run(run())


# ── dashboard-managed sources, rules and runtime auth ──────────────────────


def test_fetch_sources_crud_run_and_validation() -> None:
    client, _ = make_client()
    created = client.post(
        "/api/sources",
        json={
            "name": "my-static",
            "type": "static",
            "enabled": True,
            "proxies": ["http://8.8.8.8:8080"],
        },
    )
    assert created.status_code == 201, created.text
    source = created.json()
    assert source["name"] == "my-static"
    source_id = source["id"]

    listed = client.get("/api/sources")
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()["items"]] == ["my-static"]

    conflict = client.post(
        "/api/sources",
        json={"name": "my-static", "type": "static", "proxies": ["http://8.8.4.4:80"]},
    )
    assert conflict.status_code == 409

    private_url = client.post(
        "/api/sources",
        json={"name": "local-list", "type": "url_list", "urls": ["http://127.0.0.1:8080/a.txt"]},
    )
    assert private_url.status_code == 422

    private_static = client.post(
        "/api/sources",
        json={"name": "local-proxy", "type": "static", "proxies": ["http://127.0.0.1:8080"]},
    )
    assert private_static.status_code == 422

    run = client.post(f"/api/sources/{source_id}/run")
    assert run.status_code == 200, run.text
    payload = run.json()
    assert payload["fetched_count"] == 1
    assert payload["new_count"] == 1

    providers = client.get("/api/providers").json()["items"]
    assert any(item["name"] == "my-static" for item in providers)

    patched = client.patch(
        f"/api/sources/{source_id}",
        json={"enabled": False, "proxies": ["http://8.8.4.4:8080"]},
    )
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False
    assert patched.json()["proxies"] == ["http://8.8.4.4:8080"]

    deleted = client.delete(f"/api/sources/{source_id}")
    assert deleted.status_code == 200
    assert client.get("/api/sources").json()["items"] == []


def test_rules_crud_and_selection_enforcement() -> None:
    client, store = make_client()
    asyncio.run(
        store.add_proxy(
            "elite",
            ProxyEndpoint(
                id="http-8.8.8.8-8080",
                scheme="http",
                host="8.8.8.8",
                port=8080,
                source="test",
                country="US",
                anonymity="elite",
                score=95,
                status="elite",
            ),
        )
    )
    asyncio.run(
        store.add_proxy(
            "elite",
            ProxyEndpoint(
                id="http-1.1.1.1-8080",
                scheme="http",
                host="1.1.1.1",
                port=8080,
                source="test",
                country="DE",
                anonymity="elite",
                score=94,
                status="elite",
            ),
        )
    )

    deny_us = client.post(
        "/api/rules",
        json={"name": "deny-us", "action": "deny", "priority": 10, "countries": ["us"]},
    )
    assert deny_us.status_code == 201, deny_us.text
    assert deny_us.json()["countries"] == ["US"]
    rule_id = deny_us.json()["id"]

    first = client.get("/api/proxy")
    assert first.status_code == 200
    assert first.json()["host"] == "1.1.1.1"

    # An allow rule above the deny rule overrides it.
    allow_us = client.post(
        "/api/rules",
        json={"name": "allow-us", "action": "allow", "priority": 20, "countries": ["US"]},
    )
    assert allow_us.status_code == 201
    second = client.get("/api/proxy")
    assert second.status_code == 200
    assert second.json()["host"] == "8.8.8.8"

    # A catch-all deny below the allow rule blocks the German proxy.
    catch_all = client.post(
        "/api/rules",
        json={"name": "deny-rest", "action": "deny", "priority": 0},
    )
    assert catch_all.status_code == 201
    listed = client.get("/api/proxy/list?pool=elite").json()["items"]
    rule_set = ProxyRuleSet(asyncio.run(store.list_proxy_rules()))
    us = ProxyEndpoint.model_validate(next(p for p in listed if p["host"] == "8.8.8.8"))
    de = ProxyEndpoint.model_validate(next(p for p in listed if p["host"] == "1.1.1.1"))
    assert rule_set.allows(us) is True
    assert rule_set.allows(de) is False
    assert client.get("/api/proxy").json()["host"] == "8.8.8.8"

    updated = client.patch(f"/api/rules/{rule_id}", json={"enabled": False})
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False

    invalid = client.post(
        "/api/rules", json={"name": "bad", "host_pattern": "([a-z"}
    )
    assert invalid.status_code == 422

    for item in client.get("/api/rules").json()["items"]:
        deleted = client.delete(f"/api/rules/{item['id']}")
        assert deleted.status_code == 200
    assert client.get("/api/rules").json()["items"] == []


def test_admin_credentials_can_be_updated_from_dashboard() -> None:
    client, store = make_client()
    initial = client.get("/api/settings/security")
    assert initial.status_code == 200
    assert initial.json() == {
        "username": "admin",
        "auth_source": "runtime",
        "configured": True,
        "turnstile_enabled": False,
    }

    wrong = client.put(
        "/api/settings/security",
        json={
            "current_password": "not-the-password",
            "username": "root",
            "password": "long-password-1",
        },
    )
    assert wrong.status_code == 400

    updated = client.put(
        "/api/settings/security",
        json={
            "current_password": "test-password-2333",
            "username": "root",
            "password": "long-password-1",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["username"] == "root"
    assert body["auth_source"] == "runtime"

    persisted = asyncio.run(load_runtime_auth(store))
    assert persisted is not None and persisted.username == "root"
    assert "long-password-1" not in persisted.password_hash
    raw_kv = asyncio.run(store.get_kv("runtime:auth"))
    assert raw_kv is not None and "long-password-1" not in raw_kv

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/stats").status_code == 401
    old_login = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "test-password-2333"},
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/api/auth/login",
        json={"username": "root", "password": "long-password-1"},
    )
    assert new_login.status_code == 200
    assert client.get("/api/stats").status_code == 200


def test_runtime_auth_survives_restart(tmp_path: Path) -> None:
    db_path = str(tmp_path / "pool.db")

    app1 = create_app()
    app1.state.store = SQLiteStore(db_path)
    asyncio.run(persist_admin(app1.state.store))

    app2 = create_app()
    app2.state.store = SQLiteStore(db_path)
    with TestClient(app2) as client:
        assert client.get("/api/stats").status_code == 401
        assert client.get("/api/settings/security").status_code == 401
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "test-password-2333"},
        )
        assert login.status_code == 200
        assert client.get("/api/stats").status_code == 200
