from __future__ import annotations

import random
from pathlib import Path
from typing import cast

import aiosqlite

from app.models.proxy import ProxyEndpoint, ProxyFilters, ProxyPool
from app.storage.keys import POOL_NAMES, SELECTION_POOLS
from app.storage.serializers import deserialize_proxy, serialize_proxy

_DB_PATH_DEFAULT = "data/proxy_pool.db"
BEST_PROXY_CANDIDATES = 20


class SQLiteStore:
    """SQLite-backed proxy store replacing the former RedisStore.

    Implements the same public interface so that all downstream services
    continue to work unchanged.
    """

    def __init__(self, db_path: str = _DB_PATH_DEFAULT) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    @classmethod
    def from_path(cls, db_path: str = _DB_PATH_DEFAULT) -> SQLiteStore:
        return cls(db_path=db_path)

    async def _get_db(self) -> aiosqlite.Connection:
        if self._db is None:
            use_uri = self._db_path.startswith("file:")
            if not use_uri and not self._db_path.startswith(":"):
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._db = await aiosqlite.connect(self._db_path, uri=use_uri)
            self._db.row_factory = aiosqlite.Row
            await self._db.execute("PRAGMA journal_mode=WAL")
            await self._db.execute("PRAGMA synchronous=NORMAL")
            await self._db.execute("PRAGMA busy_timeout=5000")
            await self._db.execute("PRAGMA foreign_keys=ON")
            await self._init_tables(self._db)
            await self._migrate(self._db)
        return self._db

    async def ping(self) -> bool:
        """Return True when the database answers a trivial query."""
        try:
            db = await self._get_db()
            async with db.execute("SELECT 1") as cursor:
                await cursor.fetchone()
        except Exception:
            return False
        return True

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @staticmethod
    async def _init_tables(db: aiosqlite.Connection) -> None:
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS proxies (
                id TEXT PRIMARY KEY,
                pool TEXT NOT NULL,
                score INTEGER NOT NULL DEFAULT 0,
                scheme TEXT,
                anonymity TEXT,
                source TEXT,
                country TEXT,
                payload TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_proxies_pool_score
                ON proxies(pool, score DESC);
            CREATE INDEX IF NOT EXISTS idx_proxies_scheme
                ON proxies(scheme, score DESC);
            CREATE INDEX IF NOT EXISTS idx_proxies_anonymity
                ON proxies(anonymity, score DESC);
            CREATE INDEX IF NOT EXISTS idx_proxies_source
                ON proxies(source, score DESC);
            CREATE INDEX IF NOT EXISTS idx_proxies_country
                ON proxies(country, score DESC);

            CREATE TABLE IF NOT EXISTS kv_store (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                expires_at REAL
            );
            """
        )
        await db.commit()

    @staticmethod
    async def _migrate(db: aiosqlite.Connection) -> None:
        """Apply additive schema migrations tracked by PRAGMA user_version."""
        async with db.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        version = int(row[0]) if row is not None else 0

        if version < 1:
            async with db.execute("PRAGMA table_info(proxies)") as cursor:
                existing = {str(item[1]) for item in await cursor.fetchall()}
            for column, ddl in (
                ("last_checked_at", "TEXT"),
                ("cooldown_until", "TEXT"),
                ("latency_ms", "INTEGER"),
            ):
                if column not in existing:
                    await db.execute(f"ALTER TABLE proxies ADD COLUMN {column} {ddl}")
            await db.execute(
                """
                UPDATE proxies SET
                    last_checked_at = json_extract(payload, '$.last_checked_at'),
                    cooldown_until = json_extract(payload, '$.cooldown_until'),
                    latency_ms = json_extract(payload, '$.latency_ms')
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_proxies_pool_checked "
                "ON proxies(pool, last_checked_at)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_kv_expires ON kv_store(expires_at)"
            )
            await db.execute("PRAGMA user_version = 1")
            await db.commit()

    # ------------------------------------------------------------------
    # Proxy CRUD
    # ------------------------------------------------------------------

    async def add_new_raw_proxies(self, proxies: list[ProxyEndpoint]) -> int:
        """Insert unseen proxies into ``raw`` in one transaction.

        Proxies that already exist in any pool are left untouched so that a
        periodic fetch never resets the score/pool of validated proxies.
        Returns the number of rows actually inserted.
        """
        if not proxies:
            return 0
        db = await self._get_db()
        before = db.total_changes
        await db.executemany(
            """
            INSERT OR IGNORE INTO proxies
                (id, pool, score, scheme, anonymity, source, country, payload,
                 last_checked_at, cooldown_until, latency_ms)
            VALUES (?, 'raw', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    proxy.id,
                    proxy.score,
                    proxy.scheme,
                    proxy.anonymity,
                    proxy.source,
                    proxy.country,
                    serialize_proxy(proxy.model_copy(update={"status": "raw"})),
                    proxy.last_checked_at,
                    None,
                    proxy.latency_ms,
                )
                for proxy in proxies
            ],
        )
        await db.commit()
        return db.total_changes - before

    async def add_proxy(self, pool: ProxyPool, proxy: ProxyEndpoint) -> ProxyEndpoint:
        stored = proxy.model_copy(update={"status": pool})
        await self._upsert_proxy(pool, stored)
        return stored

    async def save_proxy(self, pool: ProxyPool, proxy: ProxyEndpoint) -> ProxyEndpoint:
        stored = proxy.model_copy(update={"status": pool})
        await self._upsert_proxy(pool, stored)
        return stored

    async def get_proxy(self, proxy_id: str) -> ProxyEndpoint | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE id = ?", (proxy_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return deserialize_proxy(row["payload"])

    async def remove_proxy(self, pool: ProxyPool, proxy_id: str) -> bool:
        db = await self._get_db()
        cursor = await db.execute(
            "DELETE FROM proxies WHERE id = ? AND pool = ?", (proxy_id, pool)
        )
        await db.commit()
        return cursor.rowcount > 0

    async def delete_proxy(self, proxy_id: str) -> bool:
        db = await self._get_db()
        cursor = await db.execute("DELETE FROM proxies WHERE id = ?", (proxy_id,))
        await db.commit()
        return cursor.rowcount > 0

    async def find_proxy_pool(self, proxy_id: str) -> ProxyPool | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT pool FROM proxies WHERE id = ?", (proxy_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        pool = row["pool"]
        if pool in POOL_NAMES:
            return cast(ProxyPool, pool)
        return None

    async def get_proxy_record(self, proxy_id: str) -> tuple[ProxyPool, ProxyEndpoint] | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT pool, payload FROM proxies WHERE id = ?", (proxy_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        pool = row["pool"]
        if pool not in POOL_NAMES:
            return None
        return cast(ProxyPool, pool), deserialize_proxy(row["payload"])

    async def move_proxy(
        self,
        from_pool: ProxyPool,
        to_pool: ProxyPool,
        proxy_id: str,
    ) -> ProxyEndpoint | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE id = ? AND pool = ?",
            (proxy_id, from_pool),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None

        proxy = deserialize_proxy(row["payload"]).model_copy(update={"status": to_pool})
        await db.execute(
            "UPDATE proxies SET pool = ?, score = ?, scheme = ?, anonymity = ?, "
            "source = ?, country = ?, payload = ?, last_checked_at = ?, "
            "cooldown_until = ?, latency_ms = ? WHERE id = ?",
            (to_pool, proxy.score, proxy.scheme, proxy.anonymity, proxy.source,
             proxy.country, serialize_proxy(proxy), proxy.last_checked_at,
             proxy.cooldown_until, proxy.latency_ms, proxy_id),
        )
        await db.commit()
        return proxy

    async def update_score(self, proxy_id: str, score_delta: int) -> ProxyEndpoint | None:
        located = await self.get_proxy_record(proxy_id)
        if located is None:
            return None
        pool, proxy = located
        updated = proxy.model_copy(update={"score": proxy.score + score_delta})
        await self._upsert_proxy(pool, updated)
        return updated

    # ------------------------------------------------------------------
    # Listing and selection
    # ------------------------------------------------------------------

    async def list_proxies(
        self,
        pool: ProxyPool,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ProxyEndpoint]:
        if limit <= 0:
            return []
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE pool = ? "
            "ORDER BY score DESC, id LIMIT ? OFFSET ?",
            (pool, limit, max(offset, 0)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [deserialize_proxy(row["payload"]) for row in rows]

    async def get_best_proxy(self, filters: ProxyFilters | None = None) -> ProxyEndpoint | None:
        """Pick one of the top-scored proxies, preferring ``elite`` over ``checked``.

        Proxies sharing the highest score are chosen at random so that callers
        do not all receive (and exhaust) the very same endpoint.
        """
        active_filters = filters or ProxyFilters()
        for pool in SELECTION_POOLS:
            candidates, _ = await self.list_filtered_proxies(
                pool=pool,
                filters=active_filters,
                limit=BEST_PROXY_CANDIDATES,
                offset=0,
            )
            if candidates:
                top_score = candidates[0].score
                top = [proxy for proxy in candidates if proxy.score == top_score]
                return random.choice(top)
        return None

    async def list_selectable_proxies(
        self,
        filters: ProxyFilters | None = None,
        limit: int = 50,
    ) -> list[ProxyEndpoint]:
        """Return validated (elite, then checked) proxies matching the filters."""
        active_filters = filters or ProxyFilters()
        selected: list[ProxyEndpoint] = []
        for pool in SELECTION_POOLS:
            if len(selected) >= limit:
                break
            candidates, _ = await self.list_filtered_proxies(
                pool=pool,
                filters=active_filters,
                limit=limit - len(selected),
                offset=0,
            )
            selected.extend(candidates)
        return selected

    async def list_raw_for_validation(self, limit: int = 100) -> list[ProxyEndpoint]:
        """Raw proxies to validate next: never-checked first, in random order.

        Random order keeps one huge source (or low IP ranges) from starving the
        others when the backlog is larger than a batch.
        """
        if limit <= 0:
            return []
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE pool = 'raw' "
            "ORDER BY (last_checked_at IS NOT NULL), last_checked_at, RANDOM() LIMIT ?",
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [deserialize_proxy(row["payload"]) for row in rows]

    async def list_stale_validated(
        self,
        checked_before: str,
        limit: int = 100,
    ) -> list[ProxyEndpoint]:
        """Validated proxies whose last check is older than ``checked_before``."""
        if limit <= 0:
            return []
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE pool IN ('checked', 'elite') "
            "AND (last_checked_at IS NULL OR last_checked_at < ?) "
            "ORDER BY last_checked_at LIMIT ?",
            (checked_before, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [deserialize_proxy(row["payload"]) for row in rows]

    async def release_expired_cooldown(
        self, now_iso: str, limit: int = 1000
    ) -> list[ProxyEndpoint]:
        """Move cooldown proxies whose timer elapsed back to ``raw``."""
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies WHERE pool = 'cooldown' "
            "AND (cooldown_until IS NULL OR cooldown_until <= ?) "
            "ORDER BY cooldown_until LIMIT ?",
            (now_iso, max(limit, 0)),
        ) as cursor:
            rows = await cursor.fetchall()
        released = [
            deserialize_proxy(row["payload"]).model_copy(
                update={"cooldown_until": None, "status": "raw"}
            )
            for row in rows
        ]
        if released:
            await db.executemany(
                "UPDATE proxies SET pool = 'raw', cooldown_until = NULL, payload = ? "
                "WHERE id = ?",
                [(serialize_proxy(proxy), proxy.id) for proxy in released],
            )
            await db.commit()
        return released

    async def purge_dead(self, checked_before: str) -> int:
        """Delete dead proxies last checked before ``checked_before``."""
        db = await self._get_db()
        cursor = await db.execute(
            "DELETE FROM proxies WHERE pool = 'dead' "
            "AND (last_checked_at IS NULL OR last_checked_at < ?)",
            (checked_before,),
        )
        await db.commit()
        return max(cursor.rowcount, 0)

    async def purge_expired_kv(self) -> int:
        from time import time

        db = await self._get_db()
        cursor = await db.execute(
            "DELETE FROM kv_store WHERE expires_at IS NOT NULL AND expires_at < ?",
            (time(),),
        )
        await db.commit()
        return max(cursor.rowcount, 0)

    async def list_filtered_proxies(
        self,
        pool: ProxyPool | None,
        filters: ProxyFilters | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ProxyEndpoint], int]:
        active_filters = filters or ProxyFilters()
        if limit <= 0:
            return [], 0

        db = await self._get_db()
        where_clauses: list[str] = []
        params: list[object] = []

        if pool is not None:
            where_clauses.append("pool = ?")
            params.append(pool)

        if active_filters.scheme is not None:
            where_clauses.append("scheme = ?")
            params.append(active_filters.scheme)

        if active_filters.anonymity is not None:
            where_clauses.append("anonymity = ?")
            params.append(active_filters.anonymity)

        if active_filters.country is not None:
            where_clauses.append("country = ?")
            params.append(active_filters.country)

        if active_filters.source is not None:
            where_clauses.append("source = ?")
            params.append(active_filters.source)

        if active_filters.min_score is not None:
            where_clauses.append("score >= ?")
            params.append(active_filters.min_score)

        if active_filters.query and active_filters.query.strip():
            # The id embeds scheme, host and port, so one LIKE covers both.
            needle = active_filters.query.strip().casefold()
            escaped = (
                needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            where_clauses.append("id LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped}%")

        where_sql = " AND ".join(where_clauses) if where_clauses else "1"

        # Count total
        async with db.execute(
            f"SELECT COUNT(*) FROM proxies WHERE {where_sql}", params
        ) as cursor:
            row = await cursor.fetchone()
            total = row[0] if row is not None else 0

        # Fetch page (ordered by score DESC, then id for stability)
        page_params = [*params, limit, max(offset, 0)]
        async with db.execute(
            f"SELECT payload FROM proxies WHERE {where_sql} "
            f"ORDER BY score DESC, id LIMIT ? OFFSET ?",
            page_params,
        ) as cursor:
            rows = await cursor.fetchall()

        proxies = [deserialize_proxy(row["payload"]) for row in rows]


        return proxies, total

    async def count_by_pool(self) -> dict[ProxyPool, int]:
        db = await self._get_db()
        counts: dict[ProxyPool, int] = {pool: 0 for pool in POOL_NAMES}
        async with db.execute(
            "SELECT pool, COUNT(*) as cnt FROM proxies GROUP BY pool"
        ) as cursor:
            async for row in cursor:
                pool = row["pool"]
                if pool in counts:
                    counts[pool] = row["cnt"]
        return counts

    async def aggregate_quality(self) -> tuple[float | None, int, int]:
        """Return (average latency, total successes, total attempts) over all proxies."""
        db = await self._get_db()
        async with db.execute(
            """
            SELECT AVG(latency_ms),
                   COALESCE(SUM(json_extract(payload, '$.success_count')), 0),
                   COALESCE(SUM(json_extract(payload, '$.success_count')
                                + json_extract(payload, '$.fail_count')), 0)
            FROM proxies
            """
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None, 0, 0
        average = float(row[0]) if row[0] is not None else None
        return average, int(row[1]), int(row[2])

    async def count_by_source(self) -> dict[str, tuple[int, int]]:
        """Return ``{source: (total, validated)}``."""
        db = await self._get_db()
        counts: dict[str, tuple[int, int]] = {}
        async with db.execute(
            "SELECT source, COUNT(*), "
            "SUM(CASE WHEN pool IN ('checked', 'elite') THEN 1 ELSE 0 END) "
            "FROM proxies GROUP BY source"
        ) as cursor:
            async for row in cursor:
                counts[str(row[0])] = (int(row[1]), int(row[2] or 0))
        return counts

    async def geo_breakdown(
        self, field: str
    ) -> list[tuple[str, int, int, float | None]]:
        """Group proxies by ``country`` or ``asn``: (value, total, elite, avg latency)."""
        if field not in {"country", "asn"}:
            raise ValueError(f"unsupported geo field: {field}")
        expr = "country" if field == "country" else "json_extract(payload, '$.asn')"
        db = await self._get_db()
        async with db.execute(
            f"SELECT {expr} AS value, COUNT(*), "
            "SUM(CASE WHEN pool = 'elite' THEN 1 ELSE 0 END), AVG(latency_ms) "
            f"FROM proxies WHERE {expr} IS NOT NULL AND {expr} != '' "
            "GROUP BY value ORDER BY COUNT(*) DESC, value LIMIT 500"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            (
                str(row[0]),
                int(row[1]),
                int(row[2] or 0),
                float(row[3]) if row[3] is not None else None,
            )
            for row in rows
        ]

    async def count_geo_tagged(self) -> int:
        db = await self._get_db()
        async with db.execute(
            "SELECT COUNT(*) FROM proxies WHERE (country IS NOT NULL AND country != '') "
            "OR json_extract(payload, '$.asn') IS NOT NULL"
        ) as cursor:
            row = await cursor.fetchone()
        return int(row[0]) if row is not None else 0

    async def list_all_proxies(self) -> list[ProxyEndpoint]:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxies ORDER BY score DESC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [deserialize_proxy(row["payload"]) for row in rows]

    # ------------------------------------------------------------------
    # Session affinity
    # ------------------------------------------------------------------

    async def bind_session_proxy(
        self,
        session_id: str,
        proxy_id: str,
        ttl_seconds: int,
    ) -> None:
        from time import time

        expires_at = time() + ttl_seconds
        db = await self._get_db()
        await db.execute(
            "INSERT OR REPLACE INTO kv_store (key, value, expires_at) VALUES (?, ?, ?)",
            (f"session:{session_id}", proxy_id, expires_at),
        )
        await db.commit()

    async def get_session_proxy_id(self, session_id: str) -> str | None:
        from time import time

        db = await self._get_db()
        now = time()
        async with db.execute(
            "SELECT value, expires_at FROM kv_store WHERE key = ?",
            (f"session:{session_id}",),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        if row["expires_at"] is not None and row["expires_at"] < now:
            await db.execute("DELETE FROM kv_store WHERE key = ?", (f"session:{session_id}",))
            await db.commit()
            return None
        return row["value"]

    # ------------------------------------------------------------------
    # Admin sessions
    # ------------------------------------------------------------------

    async def save_admin_session(self, token: str, payload: str, ttl_seconds: int) -> None:
        from time import time

        expires_at = time() + ttl_seconds
        db = await self._get_db()
        await db.execute(
            "INSERT OR REPLACE INTO kv_store (key, value, expires_at) VALUES (?, ?, ?)",
            (f"admin_session:{token}", payload, expires_at),
        )
        await db.commit()

    async def get_admin_session(self, token: str) -> str | None:
        from time import time

        db = await self._get_db()
        now = time()
        async with db.execute(
            "SELECT value, expires_at FROM kv_store WHERE key = ?",
            (f"admin_session:{token}",),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        if row["expires_at"] is not None and row["expires_at"] < now:
            await db.execute(
                "DELETE FROM kv_store WHERE key = ?", (f"admin_session:{token}",)
            )
            await db.commit()
            return None
        return row["value"]

    async def delete_admin_session(self, token: str) -> bool:
        db = await self._get_db()
        result = await db.execute(
            "DELETE FROM kv_store WHERE key = ?", (f"admin_session:{token}",)
        )
        await db.commit()
        return result.rowcount > 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _upsert_proxy(self, pool: ProxyPool, proxy: ProxyEndpoint) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO proxies
                (id, pool, score, scheme, anonymity, source, country, payload,
                 last_checked_at, cooldown_until, latency_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                pool = excluded.pool,
                score = excluded.score,
                scheme = excluded.scheme,
                anonymity = excluded.anonymity,
                source = excluded.source,
                country = excluded.country,
                payload = excluded.payload,
                last_checked_at = excluded.last_checked_at,
                cooldown_until = excluded.cooldown_until,
                latency_ms = excluded.latency_ms
            """,
            (
                proxy.id,
                pool,
                proxy.score,
                proxy.scheme,
                proxy.anonymity,
                proxy.source,
                proxy.country,
                serialize_proxy(proxy),
                proxy.last_checked_at,
                proxy.cooldown_until,
                proxy.latency_ms,
            ),
        )
        await db.commit()

    # Keep interface compatible with code that calls from_url
    @classmethod
    def from_url(cls, redis_url: str, **kwargs: object) -> SQLiteStore:
        """Compatibility shim — ignores the redis_url and creates a SQLite store."""
        return cls.from_path()
