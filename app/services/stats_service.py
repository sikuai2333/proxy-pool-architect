from app.models.api import StatsResponse
from app.storage.keys import POOL_NAMES
from app.storage.sqlite_store import SQLiteStore


class StatsService:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store

    async def get_stats(self) -> StatsResponse:
        pools = await self._store.count_by_pool()
        # Aggregated in SQL over every proxy. The previous implementation
        # deserialized up to 1000 proxies per pool on every request and so
        # was both slow and wrong once a pool grew past 1000 entries.
        average_latency, successes, attempts = await self._store.aggregate_quality()

        return StatsResponse(
            pools={pool: pools.get(pool, 0) for pool in POOL_NAMES},
            total=sum(pools.values()),
            average_latency_ms=average_latency,
            success_rate=successes / attempts if attempts else None,
        )
