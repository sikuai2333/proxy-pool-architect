import asyncio
from pathlib import Path
from urllib.parse import urlparse

import httpx
from loguru import logger

from app.models.proxy import ProxyEndpoint
from app.providers.base import ProxyProvider
from app.utils.proxy_text import parse_subscription_content
from app.utils.safe_fetch import DEFAULT_MAX_BYTES, SafeFetchError, fetch_text


class ClashSubscriptionProvider(ProxyProvider):
    name = "clash_subscription"

    def __init__(
        self,
        urls: list[str],
        files: list[str],
        enabled: bool = True,
        timeout_seconds: float = 10.0,
        concurrency: int = 3,
        name: str = "clash_subscription",
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_proxies: int | None = None,
        block_private: bool = False,
    ) -> None:
        self._urls = urls
        self._files = files
        self.enabled = enabled
        self._timeout = httpx.Timeout(timeout_seconds)
        self._semaphore = asyncio.Semaphore(max(concurrency, 1))
        self.name = name
        self._max_bytes = max_bytes
        self._max_proxies = max_proxies
        self._block_private = block_private

    async def fetch(self) -> list[ProxyEndpoint]:
        if not self.enabled:
            return []

        proxies: list[ProxyEndpoint] = []
        for file_path in self._files:
            proxies.extend(self._fetch_file(file_path))

        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            results = await asyncio.gather(
                *(self._fetch_url(client, url) for url in self._urls),
                return_exceptions=False,
            )
        for result in results:
            proxies.extend(result)
        if self._max_proxies is not None and len(proxies) > self._max_proxies:
            logger.warning(
                "Source {} returned {} proxies, keeping the first {}",
                self.name,
                len(proxies),
                self._max_proxies,
            )
            proxies = proxies[: self._max_proxies]
        return proxies

    def _fetch_file(self, file_path: str) -> list[ProxyEndpoint]:
        path = Path(file_path)
        if not path.exists():
            logger.warning("Skipping missing Clash subscription file: {}", path.name)
            return []
        return self._parse_subscription(path.read_text(encoding="utf-8"), source_label=path.name)

    async def _fetch_url(self, client: httpx.AsyncClient, url: str) -> list[ProxyEndpoint]:
        url_label = self._safe_url_label(url)
        async with self._semaphore:
            try:
                # Same SSRF/size/redirect protections as every other download.
                content = await fetch_text(
                    client,
                    url,
                    max_bytes=self._max_bytes,
                    block_private=self._block_private,
                )
            except SafeFetchError as exc:
                logger.warning(
                    "Skipping Clash subscription from {}: {}",
                    url_label,
                    exc,
                )
                return []
        return self._parse_subscription(content, source_label=url_label)

    def _parse_subscription(self, content: str, source_label: str) -> list[ProxyEndpoint]:
        result = parse_subscription_content(content, file_type="auto", source=self.name)
        if result.adapter_required_count:
            logger.info(
                "Detected {} adapter-required subscription nodes from {}",
                result.adapter_required_count,
                source_label,
            )
        if result.unsupported_count:
            logger.info(
                "Skipped {} unsupported subscription nodes from {}",
                result.unsupported_count,
                source_label,
            )
        if result.invalid_count:
            logger.warning(
                "Skipped {} invalid subscription entries from {}",
                result.invalid_count,
                source_label,
            )
        return result.proxies

    @staticmethod
    def _safe_url_label(url: str) -> str:
        parsed = urlparse(url)
        return parsed.hostname or "<configured url>"
