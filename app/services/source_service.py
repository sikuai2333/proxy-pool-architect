"""CRUD and provider construction for dashboard-managed fetch sources."""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlparse

from loguru import logger

from app.core.config import Settings
from app.models.fetch_source import (
    FetchSource,
    FetchSourceCreate,
    FetchSourceRunResponse,
    FetchSourceUpdate,
)
from app.providers.base import ProxyProvider
from app.providers.clash_subscription_provider import ClashSubscriptionProvider
from app.providers.manager import ProviderManager
from app.providers.static_provider import StaticProvider
from app.providers.url_list_provider import UrlListProvider
from app.services.fetch_service import FetchService
from app.services.geo_service import GeoResolver
from app.services.runtime_activity_service import RuntimeActivityService
from app.services.source_health_service import SourceHealthService
from app.storage.sqlite_store import SQLiteStore
from app.utils.proxy_url import ProxyUrlParseError, parse_proxy_url
from app.utils.safe_fetch import is_private_host_literal
from app.utils.time import utc_now_iso


class SourceError(ValueError):
    """Base error for fetch-source operations."""

    status_code = 400


class SourceNotFoundError(SourceError):
    status_code = 404


class SourceConflictError(SourceError):
    status_code = 409


class SourceValidationError(SourceError):
    status_code = 422


def build_provider_from_source(source: FetchSource, settings: Settings) -> ProxyProvider:
    if source.type == "static":
        return StaticProvider(proxies=source.proxies, enabled=source.enabled, name=source.name)
    if source.type == "clash":
        return ClashSubscriptionProvider(
            urls=source.urls,
            files=[],
            enabled=source.enabled,
            timeout_seconds=settings.provider_url_timeout_seconds,
            concurrency=settings.provider_url_concurrency,
            name=source.name,
            max_bytes=settings.provider_url_max_bytes,
            max_proxies=settings.provider_source_max_proxies,
            block_private=settings.safe_block_private_networks,
        )
    return UrlListProvider(
        urls=source.urls,
        name=source.name,
        enabled=source.enabled,
        timeout_seconds=settings.provider_url_timeout_seconds,
        concurrency=settings.provider_url_concurrency,
        github_mirrors=settings.github_mirrors or None,
        file_type=source.file_type,
        max_bytes=settings.provider_url_max_bytes,
        max_proxies=settings.provider_source_max_proxies,
        block_private=settings.safe_block_private_networks,
    )


async def load_dynamic_providers(
    store: SQLiteStore,
    settings: Settings,
) -> list[ProxyProvider]:
    sources = await store.list_fetch_sources()
    return [build_provider_from_source(source, settings) for source in sources]


class FetchSourceService:
    def __init__(
        self,
        store: SQLiteStore,
        settings: Settings,
        runtime_activity: RuntimeActivityService | None = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._runtime_activity = runtime_activity

    async def list_sources(self) -> list[FetchSource]:
        return await self._store.list_fetch_sources()

    async def create_source(self, payload: FetchSourceCreate) -> FetchSource:
        self._validate(payload)
        existing_names = {p.name for p in ProviderManager.from_settings(self._settings).providers}
        existing_names.update(source.name for source in await self._store.list_fetch_sources())
        if payload.name in existing_names:
            raise SourceConflictError(f"a provider named {payload.name!r} already exists")

        now = utc_now_iso()
        source = FetchSource(
            id=f"src-{secrets.token_hex(6)}",
            created_at=now,
            updated_at=now,
            **payload.model_dump(),
        )
        await self._store.save_fetch_source(source)
        self._record("fetch_source_created", f"Fetch source {source.name} was created.")
        return source

    async def update_source(self, source_id: str, payload: FetchSourceUpdate) -> FetchSource:
        current = await self._store.get_fetch_source(source_id)
        if current is None:
            raise SourceNotFoundError("fetch source not found")
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        merged = {**current.model_dump(), **changes}
        try:
            validated = FetchSourceCreate.model_validate(
                {key: merged[key] for key in FetchSourceCreate.model_fields}
            )
        except ValueError as exc:
            raise SourceValidationError(str(exc)) from exc
        if validated.name != current.name:
            existing_names = {
                p.name for p in ProviderManager.from_settings(self._settings).providers
            }
            existing_names.update(s.name for s in await self._store.list_fetch_sources())
            if validated.name in existing_names:
                raise SourceConflictError(f"a provider named {validated.name!r} already exists")
        self._validate(validated)
        updated = current.model_copy(
            update={**validated.model_dump(), "updated_at": utc_now_iso()}
        )
        await self._store.save_fetch_source(updated)
        if validated.enabled and not current.enabled:
            await self._store.clear_source_auto_disable(updated.name)
        self._record("fetch_source_updated", f"Fetch source {updated.name} was updated.")
        return updated

    async def delete_source(self, source_id: str) -> bool:
        deleted = await self._store.delete_fetch_source(source_id)
        if deleted:
            self._record("fetch_source_deleted", f"Fetch source {source_id} was deleted.")
        return deleted

    async def run_source(self, source_id: str) -> FetchSourceRunResponse:
        current = await self._store.get_fetch_source(source_id)
        if current is None:
            raise SourceNotFoundError("fetch source not found")
        provider = build_provider_from_source(
            current.model_copy(update={"enabled": True}), self._settings
        )
        manager = ProviderManager([provider], concurrency=1)
        service = FetchService(
            manager,
            self._store,
            geo_resolver=GeoResolver.from_settings(self._settings),
        )
        report = await service.fetch_to_raw_pool_with_report()
        result = report.provider_results[0] if report.provider_results else None
        if self._runtime_activity is not None:
            self._runtime_activity.record_provider_fetch_results(
                report.provider_results, report.fetched_at
            )
        try:
            health_service = SourceHealthService(self._store, self._settings)
            await health_service.record_fetch_results(
                report.provider_results, report.fetched_at
            )
            await health_service.evaluate_auto_disable()
        except Exception:
            logger.opt(exception=True).warning("Source health update failed")
        if self._runtime_activity is not None:
            self._runtime_activity.record_event(
                "fetch_source_run",
                "warning" if result is not None and result.error else "info",
                (
                    f"Manual run of fetch source {current.name} collected "
                    f"{len(report.stored)} proxies."
                    if result is None or not result.error
                    else f"Manual run of fetch source {current.name} failed: {result.error}"
                ),
            )
        return FetchSourceRunResponse(
            source_id=current.id,
            name=current.name,
            fetched_count=result.fetched_count if result is not None else len(report.stored),
            stored_count=len(report.stored),
            new_count=report.new_count,
            fetched_at=report.fetched_at,
            error=result.error if result is not None else None,
        )

    def validate_payload(self, payload: FetchSourceCreate) -> None:
        """Public validation hook used by config import before mutating state."""
        self._validate(payload)

    def _validate(self, payload: FetchSourceCreate) -> None:
        if self._settings.safe_block_private_networks:
            for url in payload.urls:
                hostname = urlparse(url).hostname or ""
                if is_private_host_literal(hostname):
                    raise SourceValidationError(
                        "private or local source URLs are blocked by settings"
                    )
        if payload.type == "static":
            for raw in payload.proxies:
                try:
                    proxy = parse_proxy_url(raw, source=payload.name)
                except ProxyUrlParseError as exc:
                    raise SourceValidationError(
                        f"invalid static proxy {raw[:60]!r}: {exc}"
                    ) from exc
                if self._settings.safe_block_private_networks and is_private_host_literal(
                    proxy.host
                ):
                    raise SourceValidationError(
                        "private or local static proxies are blocked by settings"
                    )

    def _record(self, event_type: str, message: str) -> None:
        if self._runtime_activity is not None:
            self._runtime_activity.record_event(event_type, "info", message)
