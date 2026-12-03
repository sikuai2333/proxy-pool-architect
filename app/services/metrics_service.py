from app.storage.keys import POOL_NAMES
from app.storage.sqlite_store import SQLiteStore

METRICS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class MetricsService:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store

    async def render_prometheus(self) -> str:
        pools = await self._store.count_by_pool()
        average_latency, successes, attempts = await self._store.aggregate_quality()
        source_counts = {
            source: total for source, (total, _) in (await self._store.count_by_source()).items()
        }

        lines = [
            "# HELP proxy_pool_proxies Number of proxies by pool.",
            "# TYPE proxy_pool_proxies gauge",
        ]
        for pool in POOL_NAMES:
            lines.append(f'proxy_pool_proxies{{pool="{pool}"}} {pools.get(pool, 0)}')

        lines.extend(
            [
                "# HELP proxy_pool_total_proxies Total number of stored proxies.",
                "# TYPE proxy_pool_total_proxies gauge",
                f"proxy_pool_total_proxies {sum(pools.values())}",
                "# HELP proxy_pool_average_latency_ms "
                "Average latency for proxies with latency data.",
                "# TYPE proxy_pool_average_latency_ms gauge",
                f"proxy_pool_average_latency_ms {average_latency or 0.0}",
                "# HELP proxy_pool_success_rate Success rate across stored proxy attempts.",
                "# TYPE proxy_pool_success_rate gauge",
                f"proxy_pool_success_rate {_success_rate(successes, attempts)}",
                "# HELP proxy_pool_source_proxies Number of proxies by provider source.",
                "# TYPE proxy_pool_source_proxies gauge",
            ]
        )
        for source, count in sorted(source_counts.items()):
            lines.append(f'proxy_pool_source_proxies{{source="{_escape_label(source)}"}} {count}')

        return "\n".join(lines) + "\n"


def _success_rate(successes: int, attempts: int) -> float:
    if attempts == 0:
        return 0.0
    return successes / attempts


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
