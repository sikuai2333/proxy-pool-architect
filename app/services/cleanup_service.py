"""Proxy-library cleanup: per-source retention, low-score purge and dedupe."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.models.cleanup import CleanupRunResponse, CleanupSettings
from app.models.proxy import ProxyEndpoint
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import parse_utc_datetime

CLEANUP_KV_KEY = "runtime:cleanup"
_POOL_RANK = {"elite": 5, "checked": 4, "raw": 3, "cooldown": 2, "dead": 1}
_NEVER_LATENCY = -(10**9)


def cleanup_settings_from_env(settings: Settings) -> CleanupSettings:
    return CleanupSettings(
        enabled=settings.cleanup_enabled,
        source_retention_limit=settings.cleanup_source_retention_limit,
        low_score_threshold=settings.cleanup_low_score_threshold,
        low_score_max_age_seconds=settings.cleanup_low_score_max_age_seconds,
        stale_raw_max_age_seconds=settings.cleanup_stale_raw_max_age_seconds,
        dedupe_endpoints=settings.cleanup_dedupe_endpoints,
    )


async def load_cleanup_settings(store: SQLiteStore, settings: Settings) -> CleanupSettings:
    raw = await store.get_kv(CLEANUP_KV_KEY)
    if raw:
        try:
            return CleanupSettings.model_validate_json(raw)
        except ValueError:
            pass
    return cleanup_settings_from_env(settings)


async def save_cleanup_settings(store: SQLiteStore, policy: CleanupSettings) -> None:
    await store.set_kv(CLEANUP_KV_KEY, policy.model_dump_json())


def _rank(proxy: ProxyEndpoint) -> tuple[int, int, int, str]:
    # Larger tuples rank better; missing latency sorts after every measured one.
    neg_latency = (
        -proxy.latency_ms if proxy.latency_ms is not None else _NEVER_LATENCY
    )
    return (
        _POOL_RANK.get(proxy.status, 0),
        proxy.score,
        neg_latency,
        proxy.last_checked_at or "",
    )


class CleanupService:
    def __init__(self, store: SQLiteStore, policy: CleanupSettings) -> None:
        self._store = store
        self._policy = policy

    async def run(self) -> CleanupRunResponse:
        policy = self._policy
        if not policy.enabled:
            return CleanupRunResponse(enabled=False)

        proxies = await self._store.list_all_proxies()
        created_map = await self._store.proxy_created_at_map()
        removed_ids: set[str] = set()
        counters = {
            "duplicates": 0,
            "over_limit": 0,
            "low_score": 0,
            "stale_raw": 0,
        }

        if policy.dedupe_endpoints:
            groups: dict[tuple[str, int], list[ProxyEndpoint]] = {}
            for proxy in proxies:
                groups.setdefault((proxy.host.lower(), proxy.port), []).append(proxy)
            for group in groups.values():
                if len(group) <= 1:
                    continue
                ranked = sorted(group, key=_rank, reverse=True)
                for proxy in ranked[1:]:
                    removed_ids.add(proxy.id)
                    counters["duplicates"] += 1

        if policy.source_retention_limit > 0:
            by_source: dict[str, list[ProxyEndpoint]] = {}
            for proxy in proxies:
                if proxy.id in removed_ids:
                    continue
                by_source.setdefault(proxy.source, []).append(proxy)
            limit = policy.source_retention_limit
            for group in by_source.values():
                if len(group) <= limit:
                    continue
                ranked = sorted(group, key=_rank, reverse=True)
                for proxy in ranked[limit:]:
                    removed_ids.add(proxy.id)
                    counters["over_limit"] += 1

        now = datetime.now(UTC)
        low_cutoff = now - timedelta(seconds=policy.low_score_max_age_seconds)
        raw_cutoff = now - timedelta(seconds=policy.stale_raw_max_age_seconds)
        for proxy in proxies:
            if proxy.id in removed_ids:
                continue
            if proxy.status == "raw":
                marker = proxy.last_checked_at or created_map.get(proxy.id)
                if marker and _is_older_than(marker, raw_cutoff):
                    removed_ids.add(proxy.id)
                    counters["stale_raw"] += 1
                continue
            if proxy.score > policy.low_score_threshold:
                continue
            if proxy.last_checked_at is None:
                continue
            if _is_older_than(proxy.last_checked_at, low_cutoff):
                removed_ids.add(proxy.id)
                counters["low_score"] += 1

        if removed_ids:
            await self._store.delete_proxies(sorted(removed_ids))
        return CleanupRunResponse(
            enabled=True,
            removed_over_limit=counters["over_limit"],
            removed_low_score=counters["low_score"],
            removed_stale_raw=counters["stale_raw"],
            removed_duplicates=counters["duplicates"],
            total_removed=sum(counters.values()),
        )


def _is_older_than(value: str, cutoff: datetime) -> bool:
    try:
        return parse_utc_datetime(value) < cutoff
    except ValueError:
        # Malformed legacy timestamps are never treated as stale.
        return False
