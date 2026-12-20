"""Load the public proxy-list source catalog (``config/github_proxy_sources.yaml``)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import BaseModel, Field, field_validator

from app.core.config import Settings
from app.models.url_import import ProxyListFileType
from app.providers.base import ProxyProvider
from app.providers.clash_subscription_provider import ClashSubscriptionProvider
from app.providers.url_list_provider import UrlListProvider

_PLAIN_FILE_TYPES = {"http", "https", "socks4", "socks5", "all"}
CatalogSourceType = Literal["url_list", "clash"]


class SourceCatalogError(ValueError):
    """Raised when the source catalog file is malformed."""


class CatalogSource(BaseModel):
    name: str = Field(min_length=1)
    type: CatalogSourceType = "url_list"
    url: str = Field(min_length=1)
    file_type: ProxyListFileType = "all"
    enabled: bool = True
    repo: str | None = None
    notes: str | None = None

    @field_validator("file_type")
    @classmethod
    def _plain_list_only(cls, value: str) -> str:
        if value not in _PLAIN_FILE_TYPES:
            allowed = sorted(set(get_args(ProxyListFileType)) & _PLAIN_FILE_TYPES)
            raise ValueError(f"catalog file_type must be one of {allowed}")
        return value

    @field_validator("url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("catalog url must be http(s)")
        return value


def load_source_catalog(path: str) -> list[CatalogSource]:
    catalog_path = Path(path)
    if not catalog_path.exists():
        return []
    payload = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    sources = payload.get("sources", []) if isinstance(payload, dict) else None
    if not isinstance(sources, list):
        raise SourceCatalogError("sources must be a list")

    parsed: list[CatalogSource] = []
    seen: set[str] = set()
    for item in sources:
        source = CatalogSource.model_validate(item)
        if source.name in seen:
            raise SourceCatalogError(f"duplicate source name: {source.name}")
        seen.add(source.name)
        parsed.append(source)
    return parsed


def build_catalog_providers(settings: Settings) -> list[ProxyProvider]:
    """One provider per catalog entry (plain URL list or Clash subscription)."""
    if not settings.provider_source_catalog_enabled:
        return []
    providers: list[ProxyProvider] = []
    for source in load_source_catalog(settings.provider_source_catalog_file):
        if source.type == "clash":
            providers.append(
                ClashSubscriptionProvider(
                    urls=[source.url],
                    files=[],
                    name=source.name,
                    enabled=source.enabled,
                    timeout_seconds=settings.provider_url_timeout_seconds,
                    concurrency=1,
                    max_bytes=settings.provider_url_max_bytes,
                    max_proxies=settings.provider_source_max_proxies,
                    block_private=settings.safe_block_private_networks,
                )
            )
            continue
        providers.append(
            UrlListProvider(
                urls=[source.url],
                name=source.name,
                enabled=source.enabled,
                timeout_seconds=settings.provider_url_timeout_seconds,
                concurrency=1,
                github_mirrors=settings.github_mirrors or None,
                file_type=source.file_type,
                max_bytes=settings.provider_url_max_bytes,
                max_proxies=settings.provider_source_max_proxies,
                block_private=settings.safe_block_private_networks,
            )
        )
    return providers
