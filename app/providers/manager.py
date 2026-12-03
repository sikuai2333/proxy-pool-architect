import asyncio
from urllib.parse import urlparse

from app.core.config import Settings
from app.models.provider import ProviderFetchResult
from app.models.proxy import ProxyEndpoint
from app.providers.base import ProxyProvider
from app.providers.config_loader import build_providers_from_specs, load_provider_specs
from app.providers.source_catalog import build_catalog_providers
from app.providers.static_provider import StaticProvider
from app.providers.url_list_provider import UrlListProvider


def _derive_source_name(url: str) -> str:
    """Derive a short provider name from a proxy list URL."""
    parsed = urlparse(url)
    host = parsed.hostname or "unknown"
    path = parsed.path.strip("/")

    # GitHub raw URLs: raw.githubusercontent.com/user/repo/branch/file.txt
    if host == "raw.githubusercontent.com":
        parts = path.split("/")
        if len(parts) >= 4:
            user = parts[0]
            repo = parts[1]
            filename = parts[-1].replace(".txt", "")
            return f"{user}/{repo}/{filename}".lower()

    # Fallback: use host
    return host.replace(".", "-")


class ProviderManager:
    def __init__(self, providers: list[ProxyProvider], concurrency: int = 5) -> None:
        self._providers = providers
        self._concurrency = max(concurrency, 1)

    @classmethod
    def from_settings(cls, settings: Settings) -> "ProviderManager":
        provider_specs = load_provider_specs(settings.provider_config_file)
        catalog_providers = build_catalog_providers(settings)
        if provider_specs:
            return cls(
                _unique_by_name(
                    [*build_providers_from_specs(provider_specs, settings), *catalog_providers]
                ),
                concurrency=settings.provider_url_concurrency,
            )

        providers: list[ProxyProvider] = [
            StaticProvider(
                proxies=settings.provider_static_proxies,
                enabled=settings.provider_static_enabled,
            ),
        ]

        # Each URL becomes its own named provider for granular tracking
        if settings.provider_url_lists_enabled and settings.provider_url_list_urls:
            for url in settings.provider_url_list_urls:
                name = _derive_source_name(url)
                providers.append(
                    UrlListProvider(
                        urls=[url],
                        name=name,
                        enabled=True,
                        timeout_seconds=settings.provider_url_timeout_seconds,
                        concurrency=settings.provider_url_concurrency,
                        github_mirrors=settings.github_mirrors or None,
                        max_bytes=settings.provider_url_max_bytes,
                        max_proxies=settings.provider_source_max_proxies,
                    )
                )

        providers.extend(catalog_providers)
        return cls(
            providers=_unique_by_name(providers),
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


def _unique_by_name(providers: list[ProxyProvider]) -> list[ProxyProvider]:
    """Drop later providers that reuse a name; names key the per-source stats."""
    seen: set[str] = set()
    unique: list[ProxyProvider] = []
    for provider in providers:
        if provider.name in seen:
            continue
        seen.add(provider.name)
        unique.append(provider)
    return unique
