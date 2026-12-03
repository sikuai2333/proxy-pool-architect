from app.models.proxy import ProxyEndpoint
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso


class CooldownService:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store

    async def release_expired(self, limit: int = 1000) -> list[ProxyEndpoint]:
        """Move cooldown proxies whose timer elapsed back to the raw pool.

        The expiry filter runs in SQL so expired entries are found regardless of
        how many still-cooling proxies sit in front of them.
        """
        return await self._store.release_expired_cooldown(utc_now_iso(), limit=limit)
