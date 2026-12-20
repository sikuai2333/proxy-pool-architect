"""Tests for API keys, subscriptions, rules v2, source health, config transfer, cleanup."""

from __future__ import annotations

import asyncio
import base64
import json
import tempfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import yaml

from app.core.config import Settings
from app.models.api_key import ApiKeyCreate
from app.models.cleanup import CleanupSettings
from app.models.fetch_source import FetchSourceCreate, FetchSourceUpdate
from app.models.provider import ProviderFetchResult
from app.models.proxy import ProxyEndpoint
from app.models.rule import ProxyRuleCreate, SelectionPolicy
from app.services.api_key_service import ApiKeyService, api_key_rate_limiter
from app.services.cleanup_service import CleanupService, save_cleanup_settings
from app.services.rule_service import rule_matches, select_best_from
from app.services.source_health_service import SourceHealthService
from app.services.source_service import FetchSourceService
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso
from tests.test_hardening_and_runtime import make_client

ADMIN_AUTH = ("admin", "test-password-2333")


def _elite(host: str, port: int = 8080, **extra: object) -> ProxyEndpoint:
    fields: dict[str, object] = {
        "source": "test",
        "country": "US",
        "anonymity": "elite",
        "score": 90,
        "status": "elite",
    }
    fields.update(extra)
    scheme = str(fields.get("scheme", "http"))
    fields["id"] = extra.get("id") or f"{scheme}-{host}-{port}"
    fields["scheme"] = scheme
    fields["host"] = host
    fields["port"] = port
    return ProxyEndpoint.model_validate(fields)


def _login_admin(client) -> None:
    login = client.post(
        "/api/auth/login",
        json={"username": ADMIN_AUTH[0], "password": ADMIN_AUTH[1]},
    )
    assert login.status_code == 200, login.text


# ── API keys ────────────────────────────────────────────────────────────────


def test_api_key_lifecycle_auth_restrictions_and_rate_limit() -> None:
    api_key_rate_limiter.reset()
    client, store = make_client()
    asyncio.run(store.add_proxy("elite", _elite("8.8.8.8", scheme="socks5")))
    asyncio.run(store.add_proxy("elite", _elite("9.9.9.9", scheme="http")))
    asyncio.run(store.add_proxy("elite", _elite("1.1.1.1", scheme="socks5", country="DE")))

    _login_admin(client)
    created = client.post(
        "/api/api-keys",
        json={
            "name": "app-one",
            "allowed_schemes": ["socks5"],
            "allowed_countries": ["us"],
            "rate_limit_per_minute": 100,
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    raw_key = body["key"]
    key_id = body["id"]
    assert raw_key.startswith("pp_")
    assert body["subscription_token"].startswith("sub_")

    limited_key = client.post(
        "/api/api-keys",
        json={"name": "burst", "rate_limit_per_minute": 2},
    )
    assert limited_key.status_code == 201
    limited_raw = limited_key.json()["key"]

    listed = client.get("/api/api-keys")
    assert listed.status_code == 200
    assert raw_key not in listed.text
    assert limited_raw not in listed.text
    assert listed.json()["items"][0]["key_prefix"] == raw_key[:10]

    # Duplicate names are rejected.
    duplicate = client.post("/api/api-keys", json={"name": "app-one"})
    assert duplicate.status_code == 409

    # Admin session is no longer used: the key alone authorises /api/proxy.
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/proxy").status_code == 401
    by_header = client.get("/api/proxy", headers={"X-API-Key": raw_key})
    assert by_header.status_code == 200, by_header.text
    assert by_header.json()["host"] == "8.8.8.8"

    forbidden_scheme = client.get(
        "/api/proxy?scheme=http", headers={"X-API-Key": raw_key}
    )
    assert forbidden_scheme.status_code == 403
    forbidden_country = client.get(
        "/api/proxy?country=DE", headers={"X-API-Key": raw_key}
    )
    assert forbidden_country.status_code == 403

    # Bearer token and list filtering behave the same.
    listed_proxies = client.get(
        "/api/proxy/list", headers={"Authorization": f"Bearer {raw_key}"}
    )
    assert listed_proxies.status_code == 200
    items = listed_proxies.json()["items"]
    assert [item["host"] for item in items] == ["8.8.8.8"]

    # Third request inside one minute exceeds rate_limit_per_minute=2.
    assert client.get("/api/proxy", headers={"X-API-Key": limited_raw}).status_code == 200
    assert client.get("/api/proxy", headers={"X-API-Key": limited_raw}).status_code == 200
    limited = client.get("/api/proxy", headers={"X-API-Key": limited_raw})
    assert limited.status_code == 429
    assert "retry-after" in {name.lower() for name in limited.headers}

    # Invalid keys and admin-only routes stay closed.
    assert (
        client.get("/api/proxy", headers={"X-API-Key": "pp_not-a-real-key"}).status_code
        == 401
    )
    assert client.get("/api/stats", headers={"X-API-Key": raw_key}).status_code == 401

    usage = client.get(f"/api/api-keys/{key_id}/usage", auth=ADMIN_AUTH)
    assert usage.status_code == 200
    # Four authenticated calls: 200, two 403s (restrictions) and one list call.
    assert usage.json()["today_requests"] == 4
    assert usage.json()["request_count"] == 4
    assert usage.json()["days"][0]["requests"] == 4

    paused = client.patch(
        f"/api/api-keys/{key_id}", json={"enabled": False}, auth=ADMIN_AUTH
    )
    assert paused.status_code == 200 and paused.json()["enabled"] is False
    api_key_rate_limiter.reset()
    assert (
        client.get("/api/proxy", headers={"X-API-Key": raw_key}).status_code == 401
    )
    deleted = client.delete(f"/api/api-keys/{key_id}", auth=ADMIN_AUTH)
    assert deleted.status_code == 200
    assert client.delete(
        f"/api/api-keys/{limited_key.json()['id']}", auth=ADMIN_AUTH
    ).status_code == 200
    assert client.get("/api/api-keys", auth=ADMIN_AUTH).json()["items"] == []


def test_api_key_daily_quota() -> None:
    api_key_rate_limiter.reset()
    client, store = make_client()
    asyncio.run(store.add_proxy("elite", _elite("8.8.8.8")))
    created = client.post(
        "/api/api-keys", json={"name": "quota", "daily_quota": 1}
    )
    assert created.status_code == 201
    raw_key = created.json()["key"]
    assert client.post("/api/auth/logout").status_code == 200
    first = client.get("/api/proxy", headers={"X-API-Key": raw_key})
    assert first.status_code == 200
    second = client.get("/api/proxy", headers={"X-API-Key": raw_key})
    assert second.status_code == 429
    assert "quota" in second.json()["detail"].lower()


# ── Subscription export ─────────────────────────────────────────────────────


def test_subscription_exports_and_token_rotation() -> None:
    api_key_rate_limiter.reset()
    client, store = make_client()
    fresh = utc_now_iso()
    stale = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    asyncio.run(
        store.add_proxy(
            "elite",
            _elite(
                "8.8.8.8",
                1080,
                scheme="socks5",
                username="u",
                password="p",
                country="US",
                last_checked_at=fresh,
            ),
        )
    )
    asyncio.run(
        store.add_proxy(
            "checked",
            _elite("1.1.1.1", 8080, scheme="http", anonymity="elite", last_checked_at=fresh),
        )
    )
    asyncio.run(
        store.add_proxy(
            "elite",
            _elite("2.2.2.2", 8080, scheme="http", anonymity="anonymous", last_checked_at=fresh),
        )
    )
    asyncio.run(
        store.add_proxy(
            "elite",
            _elite("9.9.9.9", 1080, scheme="socks4", last_checked_at=fresh),
        )
    )
    # Transparent and stale proxies must not leak into subscriptions.
    asyncio.run(
        store.add_proxy(
            "checked",
            _elite("3.3.3.3", 8080, scheme="http", anonymity="transparent", last_checked_at=fresh),
        )
    )
    asyncio.run(
        store.add_proxy(
            "elite",
            _elite("4.4.4.4", 8080, scheme="http", anonymity="elite", last_checked_at=stale),
        )
    )

    created = client.post("/api/api-keys", json={"name": "subscriber"}).json()
    token = created["subscription_token"]
    assert created["subscription_limit"] == 30
    assert created["subscription_anonymities"] == ["elite", "anonymous"]
    assert created["subscription_max_age_seconds"] == 900

    text = client.get(f"/api/subscription/{token}/text")
    assert text.status_code == 200
    lines = text.text.strip().splitlines()
    assert "socks5://u:p@8.8.8.8:1080" in lines
    assert "http://1.1.1.1:8080" in lines
    assert "http://2.2.2.2:8080" in lines
    assert "socks4://9.9.9.9:1080" in lines
    assert not any("3.3.3.3" in line or "4.4.4.4" in line for line in lines)

    clash = client.get(f"/api/subscription/{token}/clash")
    assert clash.status_code == 200
    config = yaml.safe_load(clash.text)
    names = [entry["name"] for entry in config["proxies"]]
    assert len(names) == 3  # socks4 is skipped for Clash
    types = {entry["type"] for entry in config["proxies"]}
    assert types == {"socks5", "http"}
    groups = {group["name"]: group for group in config["proxy-groups"]}
    assert groups["AUTO"]["type"] == "url-test"
    assert groups["AUTO"]["proxies"] == names
    assert groups["AUTO"]["url"] == "http://www.gstatic.com/generate_204"
    assert groups["PROXY"]["type"] == "select"
    assert groups["PROXY"]["proxies"][0] == "AUTO"
    proxy_members = [name for name in groups["PROXY"]["proxies"] if name not in {"AUTO", "DIRECT"}]
    assert proxy_members == names
    assert "AUTO" in groups["PROXY"]["proxies"]
    assert config["rules"] == ["MATCH,PROXY"]

    v2ray = client.get(f"/api/subscription/{token}/v2ray")
    assert v2ray.status_code == 200
    decoded = base64.b64decode(v2ray.text.strip()).decode("utf-8").splitlines()
    assert len(decoded) == 4
    assert any(line.startswith("socks5://") and "#" in line for line in decoded)

    # Default path serves Clash.
    assert client.get(f"/api/subscription/{token}").status_code == 200
    assert client.get("/api/subscription/sub_invalid-token/text").status_code == 404

    rotated = client.post(f"/api/api-keys/{created['id']}/rotate-subscription")
    assert rotated.status_code == 200
    new_token = rotated.json()["subscription_token"]
    assert new_token != token
    assert client.get(f"/api/subscription/{token}/text").status_code == 404
    assert client.get(f"/api/subscription/{new_token}/text").status_code == 200

    client.patch(f"/api/api-keys/{created['id']}", json={"enabled": False})
    assert client.get(f"/api/subscription/{new_token}/text").status_code == 404


def test_subscription_export_limit_anonymity_settings_and_api_calls_unaffected() -> None:
    api_key_rate_limiter.reset()
    client, store = make_client()
    fresh = utc_now_iso()
    for host, pool, anonymity, score in (
        ("8.8.8.8", "elite", "elite", 95),
        ("8.8.4.4", "elite", "anonymous", 92),
        ("1.1.1.1", "elite", "anonymous", 88),
        ("1.0.0.1", "checked", "anonymous", 70),
    ):
        asyncio.run(
            store.add_proxy(
                pool,
                _elite(
                    host,
                    8080,
                    anonymity=anonymity,
                    score=score,
                    last_checked_at=fresh,
                ),
            )
        )

    created = client.post(
        "/api/api-keys",
        json={
            "name": "clash-small",
            "subscription_limit": 2,
            "subscription_anonymities": ["anonymous"],
            "subscription_max_age_seconds": 600,
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["subscription_limit"] == 2
    assert body["subscription_anonymities"] == ["anonymous"]
    assert body["subscription_max_age_seconds"] == 600
    token = body["subscription_token"]
    raw_key = body["key"]

    text = client.get(f"/api/subscription/{token}/text")
    assert text.status_code == 200
    lines = text.text.strip().splitlines()
    # Limited to two anonymous proxies, elite pool before checked; no elite-anonymity nodes.
    assert lines == ["http://8.8.4.4:8080", "http://1.1.1.1:8080"]

    patched = client.patch(
        f"/api/api-keys/{body['id']}",
        json={
            "subscription_limit": 50,
            "subscription_anonymities": ["elite", "anonymous"],
            "subscription_max_age_seconds": 0,
        },
    )
    assert patched.status_code == 200
    assert patched.json()["subscription_limit"] == 50
    assert patched.json()["subscription_anonymities"] == ["elite", "anonymous"]
    assert patched.json()["subscription_max_age_seconds"] == 0
    assert len(client.get(f"/api/subscription/{token}/text").text.strip().splitlines()) == 4

    invalid = client.patch(
        f"/api/api-keys/{body['id']}",
        json={"subscription_anonymities": []},
    )
    assert invalid.status_code == 422

    # Programmatic calls keep using the full selectable pool, not the small subscription cap.
    assert client.post("/api/auth/logout").status_code == 200
    programmatic = client.get("/api/proxy?anonymity=elite", headers={"X-API-Key": raw_key})
    assert programmatic.status_code == 200
    assert programmatic.json()["id"] == "http-8.8.8.8-8080"


# ── Rules v2: ASN, schedule, tester, source weights ──────────────────────────


def test_rule_schedule_asn_and_validation() -> None:
    monday_10 = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)  # Monday
    rule = ProxyRuleCreate(
        name="business",
        action="deny",
        asns=["64500"],
        weekdays=[0],
        active_from="09:00",
        active_to="17:00",
    )
    assert rule.asns == ["AS64500"]
    proxy = _elite("8.8.8.8", asn="AS64500")
    assert rule_matches(rule, proxy, now=monday_10) is True
    assert rule_matches(rule, proxy, now=monday_10.replace(hour=18)) is False
    assert rule_matches(rule, proxy, now=datetime(2026, 1, 6, 10, 0, tzinfo=UTC)) is False
    assert rule_matches(rule, _elite("9.9.9.9", asn="AS15169"), now=monday_10) is False

    # Window wrapping midnight and numeric ASN shorthand.
    overnight = ProxyRuleCreate(
        name="night", asns=["15169"], active_from="22:00", active_to="02:00"
    )
    assert overnight.asns == ["AS15169"]
    google = _elite("9.9.9.9", asn="AS15169")
    assert rule_matches(overnight, google, now=monday_10.replace(hour=23)) is True
    assert rule_matches(overnight, google, now=monday_10.replace(hour=1)) is True
    assert rule_matches(overnight, google, now=monday_10.replace(hour=12)) is False

    for bad in (
        {"name": "bad", "asns": ["not-an-asn"]},
        {"name": "bad", "active_from": "25:00", "active_to": "02:00"},
        {"name": "bad", "active_from": "09:00"},
        {"name": "bad", "weekdays": [7]},
    ):
        try:
            ProxyRuleCreate.model_validate(bad)
        except ValueError:
            continue
        raise AssertionError(f"expected validation error for {bad}")


def test_rule_tester_and_source_weights() -> None:
    api_key_rate_limiter.reset()
    client, store = make_client()
    asyncio.run(
        store.add_proxy("elite", _elite("8.8.8.8", asn="AS64500", source="alpha"))
    )
    asyncio.run(
        store.add_proxy("elite", _elite("9.9.9.9", asn="AS15169", source="beta"))
    )

    deny = client.post(
        "/api/rules",
        json={"name": "deny-google", "action": "deny", "priority": 5, "asns": ["AS15169"]},
    )
    assert deny.status_code == 201, deny.text

    tested = client.post("/api/rules/test", json={"limit": 100})
    assert tested.status_code == 200, tested.text
    result = tested.json()
    assert result["evaluated"] == 2
    assert result["allowed"] == 1
    assert result["denied"] == 1
    assert result["selected_proxy_id"] == "http-8.8.8.8-8080"
    hit = next(item for item in result["rule_hits"] if item["rule_id"] == deny.json()["id"])
    assert hit["hits"] == 1 and hit["condition_matches"] == 1

    weights = client.put(
        "/api/settings/selection",
        json={"source_weights": {"alpha": -40, "beta": 40}},
    )
    assert weights.status_code == 200
    assert client.get("/api/settings/selection").json()["source_weights"] == {
        "alpha": -40,
        "beta": 40,
    }
    # Disable the deny rule; the weight boost must route to beta.
    client.patch(f"/api/rules/{deny.json()['id']}", json={"enabled": False})
    hosts = {
        client.get("/api/proxy").json()["host"] for _ in range(6)
    }
    assert hosts == {"9.9.9.9"}

    # Direct helper sanity: weights adjust ranking inside one pool.
    candidates = [
        _elite("8.8.8.8", source="low"),
        _elite("9.9.9.9", source="high"),
    ]
    picked = select_best_from(candidates, {"low": -50, "high": 50})
    assert picked is not None and picked.source == "high"
    assert SelectionPolicy(source_weights={"x": 50}).source_weights == {"x": 50}


# ── Source health and auto-disable ──────────────────────────────────────────


def test_source_health_auto_disable_and_reenable() -> None:
    async def scenario() -> None:
        store = SQLiteStore(tempfile.mktemp(suffix=".db"))
        settings = Settings(
            db_path=tempfile.mktemp(suffix=".db"),
            provider_static_enabled=False,
            source_max_consecutive_failures=2,
            source_zero_valid_min_attempts=2,
        )
        source_service = FetchSourceService(store, settings)
        first = await source_service.create_source(
            FetchSourceCreate(
                name="flaky",
                type="static",
                proxies=["http://8.8.8.8:8080", "http://9.9.9.9:8080"],
            )
        )
        second = await source_service.create_source(
            FetchSourceCreate(
                name="empty",
                type="static",
                proxies=["http://1.1.1.1:8080"],
            )
        )
        health = SourceHealthService(store, settings)
        now = utc_now_iso()
        failure = ProviderFetchResult(
            name="flaky", enabled=True, fetched_count=0, error="timeout"
        )
        await health.record_fetch_results([failure], now)
        assert await health.evaluate_auto_disable() == []
        await health.record_fetch_results([failure], now)
        assert await health.evaluate_auto_disable() == ["flaky"]
        reloaded = await store.get_fetch_source(first.id)
        assert reloaded is not None and reloaded.enabled is False
        record = await store.get_source_health("flaky")
        assert record is not None and "consecutive" in (record.auto_disabled_reason or "")

        # A disabled source is not evaluated again; the other is untouched.
        assert await health.evaluate_auto_disable() == []

        # Zero-valid detection counts validation outcomes (via the store API).
        await store.record_source_validations({"empty": (2, 0)}, now)
        await store.record_source_validations(
            {"flaky": (5, 5)}, now
        )  # disabled source stays disabled
        assert await health.evaluate_auto_disable() == ["empty"]
        empty = await store.get_fetch_source(second.id)
        assert empty is not None and empty.enabled is False
        empty_health = await store.get_source_health("empty")
        assert empty_health is not None
        assert "no valid proxies" in (empty_health.auto_disabled_reason or "")

        items = {item.name: item for item in await health.list_health()}
        assert items["flaky"].auto_disabled_at is not None
        assert items["flaky"].origin == "dynamic"

        # Re-enabling via the service resets the auto-disable state.
        await source_service.update_source(first.id, FetchSourceUpdate(enabled=True))
        reset = await store.get_source_health("flaky")
        assert reset is not None and reset.auto_disabled_at is None
        assert reset.consecutive_failures == 0 and reset.validation_attempts == 0
        assert await health.evaluate_auto_disable() == []
        await store.close()

    asyncio.run(scenario())


def test_source_health_endpoint_reports_proxy_stats() -> None:
    client, store = make_client()
    asyncio.run(
        store.add_proxy("elite", _elite("8.8.8.8", source="static"))
    )
    asyncio.run(
        store.add_proxy(
            "checked",
            ProxyEndpoint(
                id="http-9.9.9.9-8080",
                scheme="http",
                host="9.9.9.9",
                port=8080,
                source="static",
                success_count=3,
                fail_count=1,
                score=40,
                status="checked",
                latency_ms=200,
            ),
        )
    )
    asyncio.run(
        store.record_source_fetch(
            "static", ok=True, fetched_count=5, error=None, at=utc_now_iso()
        )
    )
    response = client.get("/api/source-health")
    assert response.status_code == 200, response.text
    items = {item["name"]: item for item in response.json()["items"]}
    static = items["static"]
    assert static["origin"] == "configured"
    assert static["total_proxies"] == 2
    assert static["validated_proxies"] == 2
    assert static["elite_proxies"] == 1
    assert static["attempt_success_rate"] == 0.75
    assert static["fetch_runs"] == 1
    assert static["last_fetch_count"] == 5


def test_validation_outcomes_are_aggregated_per_source() -> None:
    async def scenario() -> None:
        store = SQLiteStore(tempfile.mktemp(suffix=".db"))
        health = SourceHealthService(store)
        outcomes = [
            SimpleNamespace(
                proxy=_elite("8.8.8.8", source="s1"), target_pool="checked"
            ),
            SimpleNamespace(proxy=_elite("9.9.9.9", source="s1"), target_pool="dead"),
            SimpleNamespace(proxy=_elite("1.1.1.1", source="s2"), target_pool="elite"),
        ]
        await health.record_validation_outcomes(outcomes)  # type: ignore[arg-type]
        s1 = await store.get_source_health("s1")
        s2 = await store.get_source_health("s2")
        assert s1 is not None and s1.validation_attempts == 2
        assert s1.validation_successes == 1
        assert s2 is not None and s2.validation_successes == 1
        await store.close()

    asyncio.run(scenario())


# ── Cleanup policy ──────────────────────────────────────────────────────────


def test_cleanup_dedupes_caps_and_purges_stale_proxies() -> None:
    async def scenario() -> None:
        store = SQLiteStore(tempfile.mktemp(suffix=".db"))
        old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        fresh = utc_now_iso()

        async def add(pool: str, proxy: ProxyEndpoint) -> None:
            await store.add_proxy(pool, proxy)  # type: ignore[arg-type]

        # s1: duplicate endpoint pair (http elite beats socks5 checked), plus
        # four unique proxies so retention_limit=3 drops the worst (raw) one.
        await add(
            "elite",
            _elite("8.8.8.8", scheme="http", source="s1", score=80, latency_ms=100),
        )
        await add(
            "checked",
            _elite(
                "8.8.8.8",
                scheme="socks5",
                source="s1",
                score=95,
                status="checked",
                latency_ms=10,
            ),
        )
        await add("elite", _elite("9.9.9.9", source="s1", score=70))
        await add("elite", _elite("4.4.4.4", source="s1", score=60))
        await add(
            "raw",
            ProxyEndpoint(
                id="http-2.2.2.2-8080",
                scheme="http",
                host="2.2.2.2",
                port=8080,
                source="s1",
                score=0,
                status="raw",
            ),
        )
        # s2: low-score stale vs fresh, plus a healthy proxy.
        await add(
            "checked",
            _elite(
                "5.5.5.5",
                source="s2",
                score=5,
                status="checked",
                last_checked_at=old,
            ),
        )
        await add(
            "checked",
            _elite(
                "6.6.6.6",
                source="s2",
                score=5,
                status="checked",
                last_checked_at=fresh,
            ),
        )
        await add(
            "checked",
            _elite(
                "3.3.3.3",
                source="s2",
                score=50,
                status="checked",
                last_checked_at=fresh,
            ),
        )
        # s3: stale raw proxy (created long ago, never checked).
        await add(
            "raw",
            ProxyEndpoint(
                id="http-7.7.7.7-1080",
                scheme="http",
                host="7.7.7.7",
                port=1080,
                source="s3",
                status="raw",
            ),
        )
        db = await store._get_db()
        await db.execute(
            "UPDATE proxies SET created_at = ? WHERE id = ?",
            (old, "http-7.7.7.7-1080"),
        )
        await db.commit()

        policy = CleanupSettings(
            enabled=True,
            source_retention_limit=3,
            low_score_threshold=10,
            low_score_max_age_seconds=3600,
            stale_raw_max_age_seconds=3600,
            dedupe_endpoints=True,
        )
        result = await CleanupService(store, policy).run()
        assert result.removed_duplicates == 1
        assert result.removed_over_limit == 1
        assert result.removed_low_score == 1
        assert result.removed_stale_raw == 1
        assert result.total_removed == 4

        remaining = {proxy.id for proxy in await store.list_all_proxies()}
        assert remaining == {
            "http-8.8.8.8-8080",
            "http-9.9.9.9-8080",
            "http-4.4.4.4-8080",
            "http-6.6.6.6-8080",
            "http-3.3.3.3-8080",
        }
        disabled = await CleanupService(
            store, policy.model_copy(update={"enabled": False})
        ).run()
        assert disabled.enabled is False and disabled.total_removed == 0
        await store.close()

    asyncio.run(scenario())


def test_cleanup_settings_endpoints_and_manual_run() -> None:
    client, store = make_client()
    asyncio.run(
        store.add_proxy(
            "checked",
            _elite(
                "5.5.5.5",
                score=1,
                status="checked",
                last_checked_at=(
                    datetime.now(UTC) - timedelta(days=30)
                ).isoformat(),
            ),
        )
    )
    initial = client.get("/api/settings/cleanup")
    assert initial.status_code == 200
    assert initial.json()["enabled"] is True

    updated = client.put(
        "/api/settings/cleanup",
        json={
            "enabled": True,
            "source_retention_limit": 100,
            "low_score_threshold": 5,
            "low_score_max_age_seconds": 60,
            "stale_raw_max_age_seconds": 60,
            "dedupe_endpoints": True,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["low_score_threshold"] == 5

    run = client.post("/api/settings/cleanup/run")
    assert run.status_code == 200, run.text
    assert run.json()["removed_low_score"] == 1
    assert client.get("/api/settings/cleanup").json()["low_score_threshold"] == 5
    invalid = client.put("/api/settings/cleanup", json={"low_score_threshold": 1000})
    assert invalid.status_code == 422


# ── Config export / import ──────────────────────────────────────────────────


def test_config_export_import_roundtrip_merge_and_replace() -> None:
    client, store = make_client()
    created_source = client.post(
        "/api/sources",
        json={
            "name": "src-a",
            "type": "static",
            "proxies": ["http://8.8.8.8:8080"],
        },
    )
    assert created_source.status_code == 201, created_source.text
    created_rule = client.post(
        "/api/rules",
        json={
            "name": "deny-de",
            "action": "deny",
            "countries": ["DE"],
            "asns": ["AS64500"],
            "weekdays": [0, 2, 4],
            "active_from": "08:00",
            "active_to": "20:00",
        },
    )
    assert created_rule.status_code == 201, created_rule.text
    assert client.put(
        "/api/settings/selection", json={"source_weights": {"src-a": 5}}
    ).status_code == 200
    asyncio.run(
        save_cleanup_settings(
            store, CleanupSettings(enabled=False, source_retention_limit=123)
        )
    )

    exported_json = client.get("/api/config/export?format=json")
    assert exported_json.status_code == 200
    assert "attachment" in exported_json.headers["content-disposition"]
    document = json.loads(exported_json.text)
    assert document["sources"][0]["name"] == "src-a"
    assert document["rules"][0]["asns"] == ["AS64500"]
    assert document["selection"]["source_weights"] == {"src-a": 5}
    assert document["cleanup"]["source_retention_limit"] == 123
    assert "password" not in exported_json.text

    exported_yaml = client.get("/api/config/export?format=yaml")
    assert exported_yaml.status_code == 200
    yaml_doc = yaml.safe_load(exported_yaml.text)
    assert yaml_doc["rules"][0]["name"] == "deny-de"

    # Merge the same document: everything updates in place.
    merged = client.post(
        "/api/config/import", json={"content": exported_json.text, "mode": "merge"}
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["sources_updated"] == 1
    assert merged.json()["rules_updated"] == 1
    assert merged.json()["cleanup_updated"] is True

    # Merge a modified document with one additional source and rule.
    document["sources"].append(
        {
            "name": "src-b",
            "type": "static",
            "enabled": True,
            "urls": [],
            "file_type": "all",
            "proxies": ["http://9.9.9.9:8080"],
        }
    )
    extra_rule = dict(document["rules"][0])
    extra_rule["name"] = "second-rule"
    extra_rule["priority"] = 3
    document["rules"].append(extra_rule)
    document["selection"]["source_weights"] = {"src-b": 9}
    merged_two = client.post(
        "/api/config/import", json={"content": json.dumps(document), "mode": "merge"}
    )
    assert merged_two.status_code == 200, merged_two.text
    payload = merged_two.json()
    assert payload["sources_created"] == 1 and payload["sources_updated"] == 1
    assert payload["rules_created"] == 1 and payload["rules_updated"] == 1
    names = {item["name"] for item in client.get("/api/sources").json()["items"]}
    assert names == {"src-a", "src-b"}
    rule_names = {item["name"] for item in client.get("/api/rules").json()["items"]}
    assert rule_names == {"deny-de", "second-rule"}
    assert client.get("/api/settings/selection").json()["source_weights"] == {"src-b": 9}

    # Replace with a document that only contains src-a and one rule.
    document["sources"] = document["sources"][:1]
    document["rules"] = document["rules"][:1]
    replaced = client.post(
        "/api/config/import", json={"content": json.dumps(document), "mode": "replace"}
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["sources_created"] == 0
    assert replaced.json()["sources_updated"] == 1
    assert replaced.json()["rules_created"] == 1
    names = {item["name"] for item in client.get("/api/sources").json()["items"]}
    assert names == {"src-a"}
    rule_names = {item["name"] for item in client.get("/api/rules").json()["items"]}
    assert rule_names == {"deny-de"}

    bad = client.post("/api/config/import", json={"content": "{not valid"})
    assert bad.status_code == 422
    private = dict(document["sources"][0])
    private["name"] = "src-evil"
    private["proxies"] = ["http://127.0.0.1:8080"]
    private_doc = {"version": 1, "sources": [private]}
    blocked = client.post(
        "/api/config/import", json={"content": json.dumps(private_doc), "mode": "merge"}
    )
    assert blocked.status_code == 422


def test_export_requires_admin_when_auth_enabled() -> None:
    client, _ = make_client()
    _login_admin(client)
    client.post("/api/auth/logout")
    assert client.get("/api/config/export").status_code == 401
    assert client.post("/api/config/import", json={"content": "{}"}).status_code == 401
    assert client.get("/api/config/export", auth=ADMIN_AUTH).status_code == 200


# ── Metrics additions ───────────────────────────────────────────────────────


def test_metrics_include_source_health_and_api_keys() -> None:
    async def scenario() -> None:
        from app.services.metrics_service import MetricsService

        store = SQLiteStore(":memory:")
        await store.add_proxy(
            "elite",
            _elite("8.8.8.8", source="alpha", success_count=3, fail_count=1),
        )
        await store.record_source_fetch(
            "alpha", ok=False, fetched_count=0, error="boom", at=utc_now_iso()
        )
        await store.record_source_validations({"alpha": (4, 3)}, utc_now_iso())
        created = await store.touch_api_key("missing", utc_now_iso(), "2026-01-01")
        assert created is None
        service = ApiKeyService(store)
        _, raw_key, _ = await service.create_key(ApiKeyCreate(name="client-a"))
        key = await service.authenticate_api_key(raw_key)
        assert key is not None
        await service.check_and_touch(key)

        text = await MetricsService(store).render_prometheus()
        assert 'proxy_pool_source_valid_rate{source="alpha"} 1.0' in text
        assert 'proxy_pool_source_attempt_success_rate{source="alpha"} 0.75' in text
        assert 'proxy_pool_source_fetch_failures{source="alpha"} 1' in text
        assert 'proxy_pool_source_consecutive_failures{source="alpha"} 1' in text
        assert 'proxy_pool_source_auto_disabled{source="alpha"} 0' in text
        assert 'proxy_pool_api_key_requests_total{id="' in text
        assert 'name="client-a"} 1' in text
        assert 'proxy_pool_api_key_today_requests{id="' in text

    asyncio.run(scenario())
