import asyncio

from app.models.proxy import ProxyEndpoint
from app.services.geo_enrich import enrich_existing_proxies
from app.services.geo_service import GeoResolver
from app.storage.sqlite_store import SQLiteStore


def test_geo_resolver_enriches_proxy_from_cidr_csv(tmp_path) -> None:
    geo_file = tmp_path / "geo.csv"
    geo_file.write_text(
        "cidr,country,asn\n1.2.3.0/24,US,AS64500\n",
        encoding="utf-8",
    )
    resolver = GeoResolver.from_csv(str(geo_file))
    proxy = ProxyEndpoint(
        id="http-1.2.3.4-8080",
        scheme="http",
        host="1.2.3.4",
        port=8080,
        source="test",
    )

    enriched = resolver.enrich(proxy)

    assert enriched.country == "US"
    assert enriched.asn == "AS64500"


def test_geo_resolver_ignores_domain_hosts(tmp_path) -> None:
    geo_file = tmp_path / "geo.csv"
    geo_file.write_text("cidr,country,asn\n1.2.3.0/24,US,AS64500\n", encoding="utf-8")
    resolver = GeoResolver.from_csv(str(geo_file))
    proxy = ProxyEndpoint(
        id="http-example.com-8080",
        scheme="http",
        host="example.com",
        port=8080,
        source="test",
    )

    assert resolver.enrich(proxy) == proxy


def test_geo_resolver_prefers_longest_prefix_and_supports_ipv6(tmp_path) -> None:
    geo_file = tmp_path / "geo.csv"
    geo_file.write_text(
        "cidr,country,asn\n"
        "1.0.0.0/8,US,AS1\n"
        "1.2.3.0/24,DE,AS2\n"
        "2001:db8::/32,JP,AS3\n",
        encoding="utf-8",
    )
    resolver = GeoResolver.from_csv(str(geo_file))

    def lookup(host: str) -> tuple[str | None, str | None]:
        proxy = ProxyEndpoint(
            id=f"http-{host}-8080",
            scheme="http",
            host=host,
            port=8080,
            source="test",
        )
        enriched = resolver.enrich(proxy)
        return enriched.country, enriched.asn

    assert lookup("1.2.3.4") == ("DE", "AS2")
    assert lookup("1.9.9.9") == ("US", "AS1")
    assert lookup("2001:db8::1") == ("JP", "AS3")
    assert lookup("9.9.9.9") == (None, None)


def test_geo_enrichment_updates_geo_without_overwriting_validation_state(tmp_path) -> None:
    geo_file = tmp_path / "geo.csv"
    geo_file.write_text("cidr,country,asn\n1.2.3.0/24,US,AS64500\n", encoding="utf-8")
    resolver = GeoResolver.from_csv(str(geo_file))

    async def run() -> None:
        store = SQLiteStore(str(tmp_path / "geo.db"))
        try:
            proxy = ProxyEndpoint(
                id="http-1.2.3.4-8080",
                scheme="http",
                host="1.2.3.4",
                port=8080,
                source="test",
                score=88,
            )
            await store.add_proxy("checked", proxy)

            updated = await enrich_existing_proxies(store, resolver)

            assert updated == 1
            record = await store.get_proxy_record(proxy.id)
            assert record is not None
            pool, stored = record
            assert pool == "checked"
            assert stored.score == 88
            assert stored.country == "US"
            assert stored.asn == "AS64500"
        finally:
            await store.close()

    asyncio.run(run())
