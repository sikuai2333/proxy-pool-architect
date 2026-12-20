import asyncio

from app.core.config import Settings
from app.models.provider import ProviderFetchResult
from app.models.proxy import ProxyEndpoint
from app.providers.base import ProxyProvider
from app.providers.config_loader import build_providers_from_specs, load_provider_specs
from app.providers.naming import derive_source_name, ensure_unique_names
from app.providers.source_catalog import build_catalog_providers
from app.providers.static_provider import StaticProvider
from app.providers.url_list_provider import UrlListProvider


class ProviderManager:
    def __init__(self, providers: list[ProxyProvider], concurrency: int = 5) -> None:
        self._providers = providers
        self._concurrency = max(concurrency, 1)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        extra_providers: list[ProxyProvider] | None = None,
    ) -> "ProviderManager":
        provider_specs = load_provider_specs(settings.provider_config_file)
        catalog_providers = build_catalog_providers(settings)
        extra = list(extra_providers or [])
        if provider_specs:
            return cls(
                ensure_unique_names(
                    [
                        *build_providers_from_specs(provider_specs, settings),
                        *catalog_providers,
                        *extra,
                    ]
                ),
                concurrency=settings.provider_url_concurrency,
            )

        providers: list[ProxyProvider] = [
            StaticProvider(
                proxies=settings.provider_static_proxies,
                enabled=settings.provider_static_enabled,
            ),
        ]

        # Each URL becomes its own named provider for granular tracking.
        if settings.provider_url_lists_enabled and settings.provider_url_list_urls:
            seen_urls: set[str] = set()
            for url in settings.provider_url_list_urls:
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                providers.append(
                    UrlListProvider(
                        urls=[url],
                        name=derive_source_name(url),
                        enabled=True,
                        timeout_seconds=settings.provider_url_timeout_seconds,
                        concurrency=settings.provider_url_concurrency,
                        github_mirrors=settings.github_mirrors or None,
                        max_bytes=settings.provider_url_max_bytes,
                        max_proxies=settings.provider_source_max_proxies,
                        block_private=settings.safe_block_private_networks,
                    )
                )

        providers.extend(catalog_providers)
        providers.extend(extra)
        return cls(
            providers=ensure_unique_names(providers),
            concurrency=settings.provider_url_concurrency,
        )

    @property
    def enabled_providers(self) -> list[ProxyProvider]:
        return [provider for provider in self._providers if provider.enabled]

    @property
    def providers(self) -> list[ProxyProvider]:
        return list(self._providers)

    async def fetch_all(self) -> list[ProxyEndpoint]:
        proxies, _ = await self.fetch_all_with_metadata()
        return proxies

    async def fetch_all_with_metadata(
        self,
    ) -> tuple[list[ProxyEndpoint], list[ProviderFetchResult]]:
        semaphore = asyncio.Semaphore(self._concurrency)

        async def run(
            provider: ProxyProvider,
        ) -> tuple[list[ProxyEndpoint], ProviderFetchResult]:
            if not provider.enabled:
                return [], ProviderFetchResult(name=provider.name, enabled=False)
            async with semaphore:
                try:
                    fetched = await provider.fetch()
                except Exception as exc:
                    detail = str(exc).strip()
                    error = exc.__class__.__name__
                    if detail and len(detail) <= 80:
                        error = f"{error}: {detail}"
                    return [], ProviderFetchResult(
                        name=provider.name,
                        enabled=True,
                        error=error,
                    )
            return fetched, ProviderFetchResult(
                name=provider.name,
                enabled=True,
                fetched_count=len(fetched),
            )

        # Providers are independent network calls: run them concurrently (bounded)
        # while keeping the configured order in the returned results.
        outcomes = await asyncio.gather(*(run(provider) for provider in self.providers))
        proxies: list[ProxyEndpoint] = []
        results: list[ProviderFetchResult] = []
        for fetched, result in outcomes:
            proxies.extend(fetched)
            results.append(result)
        return proxies, results
