"""Per-source health accounting and automatic disabling of bad sources."""

from __future__ import annotations

from loguru import logger

from app.core.config import Settings
from app.models.provider import ProviderFetchResult
from app.models.source_health import SourceHealthItem, SourceHealthRecord, SourceProxyStats
from app.models.validation import ProxyValidationOutcome
from app.providers.manager import ProviderManager
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso


class SourceHealthService:
    def __init__(self, store: SQLiteStore, settings: Settings | None = None) -> None:
        self._store = store
        self._settings = settings

    async def record_fetch_results(
        self,
        results: list[ProviderFetchResult],
        fetched_at: str,
    ) -> None:
        for result in results:
            if not result.enabled:
                continue
            ok = result.error is None and result.fetched_count > 0
            error = result.error
            if not ok and error is None:
                error = "fetched 0 proxies"
            await self._store.record_source_fetch(
                result.name,
                ok=ok,
                fetched_count=result.fetched_count,
                error=error,
                at=fetched_at,
            )

    async def record_validation_outcomes(
        self,
        outcomes: list[ProxyValidationOutcome],
    ) -> None:
        counts: dict[str, tuple[int, int]] = {}
        for outcome in outcomes:
            source = outcome.proxy.source
            attempts, successes = counts.get(source, (0, 0))
            ok = outcome.target_pool in {"checked", "elite"}
            counts[source] = (attempts + 1, successes + (1 if ok else 0))
        if counts:
            await self._store.record_source_validations(counts, utc_now_iso())

    async def evaluate_auto_disable(self) -> list[str]:
        if self._settings is None or not self._settings.source_auto_disable_enabled:
            return []
        health_map = await self._store.list_source_health()
        disabled: list[str] = []
        now = utc_now_iso()
        for source in await self._store.list_fetch_sources():
            if not source.enabled:
                continue
            health = health_map.get(source.name)
            if health is None:
                continue
            reason: str | None = None
            max_failures = self._settings.source_max_consecutive_failures
            if health.consecutive_failures >= max_failures:
                reason = f"{health.consecutive_failures} consecutive fetch failures"
            elif (
                health.validation_attempts >= self._settings.source_zero_valid_min_attempts
                and health.validation_successes == 0
            ):
                reason = (
                    f"no valid proxies after {health.validation_attempts} validation attempts"
                )
            if reason is None:
                continue
            updated = source.model_copy(update={"enabled": False, "updated_at": now})
            await self._store.save_fetch_source(updated)
            await self._store.mark_source_auto_disabled(source.name, reason, now)
            disabled.append(source.name)
            logger.warning("Fetch source {!r} auto-disabled: {}", source.name, reason)
        return disabled

    async def list_health(self) -> list[SourceHealthItem]:
        dynamic_sources = {source.name: source for source in await self._store.list_fetch_sources()}
        configured: dict[str, bool] = {}
        if self._settings is not None:
            for provider in ProviderManager.from_settings(self._settings).providers:
                configured[provider.name] = provider.enabled
        health_map = await self._store.list_source_health()
        proxy_stats = await self._store.source_proxy_stats()

        items: list[SourceHealthItem] = []
        names = sorted(
            set(dynamic_sources) | set(configured) | set(health_map) | set(proxy_stats)
        )
        for name in names:
            dynamic = dynamic_sources.get(name)
            origin = "dynamic" if dynamic is not None else "configured"
            enabled = dynamic.enabled if dynamic is not None else configured.get(name, False)
            stats = proxy_stats.get(name, SourceProxyStats())
            health = health_map.get(name, SourceHealthRecord(source=name))
            items.append(
                _build_item(
                    name=name,
                    origin=origin,
                    enabled=enabled,
                    source_id=dynamic.id if dynamic is not None else None,
                    stats=stats,
                    health=health,
                )
            )
        items.sort(key=lambda item: (0 if item.origin == "dynamic" else 1, item.name))
        return items


def _build_item(
    *,
    name: str,
    origin: str,
    enabled: bool,
    source_id: str | None,
    stats: SourceProxyStats,
    health: SourceHealthRecord,
) -> SourceHealthItem:
    attempts = stats.successes + stats.failures
    success_rate = stats.successes / attempts if attempts > 0 else None
    validation_success_rate = (
        health.validation_successes / health.validation_attempts
        if health.validation_attempts > 0
        else None
    )
    return SourceHealthItem(
        name=name,
        origin="dynamic" if origin == "dynamic" else "configured",
        enabled=enabled,
        source_id=source_id,
        total_proxies=stats.total,
        validated_proxies=stats.validated,
        elite_proxies=stats.elite,
        raw_proxies=stats.raw,
        cooldown_proxies=stats.cooldown,
        dead_proxies=stats.dead,
        avg_latency_ms=stats.avg_latency_ms,
        attempt_success_rate=success_rate,
        fetch_runs=health.fetch_runs,
        fetch_failures=health.fetch_failures,
        consecutive_failures=health.consecutive_failures,
        last_fetch_at=health.last_fetch_at,
        last_fetch_count=health.last_fetch_count,
        last_error=health.last_error,
        validation_attempts=health.validation_attempts,
        validation_successes=health.validation_successes,
        validation_success_rate=validation_success_rate,
        auto_disabled_at=health.auto_disabled_at,
        auto_disabled_reason=health.auto_disabled_reason,
    )
