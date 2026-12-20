import asyncio
from urllib.parse import urlparse

import httpx
from loguru import logger

from app.models.proxy import ProxyEndpoint
from app.models.url_import import ProxyListFileType
from app.providers.base import ProxyProvider
from app.utils.github_mirror import (
    build_mirror_urls,
    log_mirror_attempt,
    remember_working_url,
)
from app.utils.proxy_text import extract_proxies_from_text
from app.utils.safe_fetch import DEFAULT_MAX_BYTES, SafeFetchError, fetch_text


class UrlListProvider(ProxyProvider):
    """Fetch plain-text / JSON proxy lists from URLs.

    ``file_type`` tells the parser which scheme bare ``host:port`` lines use.
    Most public lists publish one file per protocol without a scheme prefix, so
    a SOCKS5 list parsed with the default would be stored as HTTP proxies.
    """

    def __init__(
        self,
        urls: list[str],
        name: str = "url_lists",
        enabled: bool = True,
        timeout_seconds: float = 10.0,
        concurrency: int = 5,
        github_mirrors: list[str] | None = None,
        file_type: ProxyListFileType = "all",
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_proxies: int | None = None,
        block_private: bool = False,
    ) -> None:
        self.name = name
        self._urls = urls
        self.enabled = enabled
        self._timeout = httpx.Timeout(timeout_seconds)
        self._semaphore = asyncio.Semaphore(concurrency)
        self._github_mirrors = github_mirrors
        self._file_type: ProxyListFileType = file_type
        self._max_bytes = max_bytes
        self._max_proxies = max_proxies
        self._block_private = block_private

    async def fetch(self) -> list[ProxyEndpoint]:
        if not self.enabled:
            return []

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            results = await asyncio.gather(
                *(self._fetch_url(client, url) for url in self._urls),
                return_exceptions=True,
            )

        proxies: list[ProxyEndpoint] = []
        errors: list[BaseException] = []
        for result in results:
            if isinstance(result, BaseException):
                errors.append(result)
                continue
            proxies.extend(result)
        if errors and not proxies:
            # Surface the failure so the provider shows up as failing instead of
            # silently reporting "0 fetched".
            raise errors[0]
        return proxies

    async def _fetch_url(self, client: httpx.AsyncClient, url: str) -> list[ProxyEndpoint]:
        url_label = self._safe_url_label(url)
        urls_to_try = build_mirror_urls(url, self._github_mirrors)
        last_error: SafeFetchError | None = None

        async with self._semaphore:
            for try_url in urls_to_try:
                if try_url != url:
                    log_mirror_attempt(try_url, url)
                try:
                    content = await fetch_text(
                        client,
                        try_url,
                        max_bytes=self._max_bytes,
                        block_private=self._block_private,
                    )
                except SafeFetchError as exc:
                    last_error = exc
                    logger.debug(
                        "Failed to fetch {} from {}: {}",
                        url_label,
                        self._safe_url_label(try_url),
                        exc,
                    )
                    continue

                remember_working_url(url, try_url)
                return self._parse_lines(content, url_label)

        logger.warning("All mirrors failed for proxy URL list from {}", url_label)
        raise last_error or SafeFetchError("fetch failed")

    def _parse_lines(self, content: str, source_label: str) -> list[ProxyEndpoint]:
        result = extract_proxies_from_text(content, file_type=self._file_type, source=self.name)
        if result.invalid_count:
            logger.info(
                "Skipped {} invalid proxy entries from {}",
                result.invalid_count,
                source_label,
            )
        proxies = result.proxies
        if self._max_proxies is not None and len(proxies) > self._max_proxies:
            logger.warning(
                "Source {} returned {} proxies, keeping the first {}",
                self.name,
                len(proxies),
                self._max_proxies,
            )
            proxies = proxies[: self._max_proxies]
        return proxies

    @staticmethod
    def _safe_url_label(url: str) -> str:
        parsed = urlparse(url)
        return parsed.hostname or "<configured url>"
