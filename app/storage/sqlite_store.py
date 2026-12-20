from __future__ import annotations

import random
from pathlib import Path
from typing import cast

import aiosqlite

from app.models.api_key import ApiKey, ApiKeyUsageDay
from app.models.fetch_source import FetchSource
from app.models.proxy import ProxyEndpoint, ProxyFilters, ProxyPool
from app.models.rule import ProxyRule
from app.models.source_health import SourceHealthRecord, SourceProxyStats
from app.storage.keys import POOL_NAMES, SELECTION_POOLS
from app.storage.serializers import deserialize_proxy, serialize_proxy
from app.utils.time import utc_now_iso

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
                payload TEXT NOT NULL,
                created_at TEXT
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

            CREATE TABLE IF NOT EXISTS fetch_sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS proxy_rules (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                subscription_token_hash TEXT UNIQUE,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS api_key_usage (
                api_key_id TEXT NOT NULL,
                day TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                subscription_requests INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (api_key_id, day)
            );

            CREATE TABLE IF NOT EXISTS source_health (
                source TEXT PRIMARY KEY,
                fetch_runs INTEGER NOT NULL DEFAULT 0,
                fetch_failures INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_fetch_at TEXT,
                last_fetch_count INTEGER,
                last_error TEXT,
                validation_attempts INTEGER NOT NULL DEFAULT 0,
                validation_successes INTEGER NOT NULL DEFAULT 0,
                auto_disabled_at TEXT,
                auto_disabled_reason TEXT,
                updated_at TEXT NOT NULL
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

        if version < 2:
            async with db.execute("PRAGMA table_info(proxies)") as cursor:
                existing = {str(item[1]) for item in await cursor.fetchall()}
            if "created_at" not in existing:
                await db.execute("ALTER TABLE proxies ADD COLUMN created_at TEXT")
            await db.execute(
                "UPDATE proxies SET created_at = ? WHERE created_at IS NULL",
                (utc_now_iso(),),
            )
            await db.execute("PRAGMA user_version = 2")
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
        now = utc_now_iso()
        await db.executemany(
            """
            INSERT OR IGNORE INTO proxies
                (id, pool, score, scheme, anonymity, source, country, payload,
                 last_checked_at, cooldown_until, latency_ms, created_at)
            VALUES (?, 'raw', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    now,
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

    async def update_proxy_geo(
        self,
        proxy_id: str,
        country: str | None,
        asn: str | None,
    ) -> bool:
        """Update only GeoIP fields so concurrent validation state is never overwritten."""
        db = await self._get_db()
        cursor = await db.execute(
            "UPDATE proxies SET country = ?, "
            "payload = json_set(payload, '$.country', ?, '$.asn', ?) "
            "WHERE id = ?",
            (country, country, asn, proxy_id),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def save_proxies_bulk(
        self,
        items: list[tuple[ProxyPool, ProxyEndpoint]],
    ) -> None:
        """Upsert many validated proxies in a single transaction/commit."""
        if not items:
            return
        db = await self._get_db()
        now = utc_now_iso()
        rows = [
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
                now,
            )
            for pool, proxy in items
        ]
        await db.executemany(
            """
            INSERT INTO proxies
                (id, pool, score, scheme, anonymity, source, country, payload,
                 last_checked_at, cooldown_until, latency_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            rows,
        )
        await db.commit()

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

        if active_filters.schemes:
            placeholders = ",".join("?" for _ in active_filters.schemes)
            where_clauses.append(f"scheme IN ({placeholders})")
            params.extend(active_filters.schemes)

        if active_filters.anonymity is not None:
            where_clauses.append("anonymity = ?")
            params.append(active_filters.anonymity)

        if active_filters.anonymities:
            placeholders = ",".join("?" for _ in active_filters.anonymities)
            where_clauses.append(f"anonymity IN ({placeholders})")
            params.extend(active_filters.anonymities)

        if active_filters.checked_since is not None:
            where_clauses.append("last_checked_at IS NOT NULL AND last_checked_at >= ?")
            params.append(active_filters.checked_since)

        if active_filters.country is not None:
            where_clauses.append("country = ?")
            params.append(active_filters.country)

        if active_filters.countries:
            placeholders = ",".join("?" for _ in active_filters.countries)
            where_clauses.append(f"country IN ({placeholders})")
            params.extend(active_filters.countries)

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

    async def list_filter_options(self) -> tuple[list[str], list[str]]:
        """Distinct non-empty countries and sources for dashboard filters."""
        db = await self._get_db()
        async with db.execute(
            "SELECT DISTINCT country FROM proxies "
            "WHERE country IS NOT NULL AND country != '' ORDER BY country"
        ) as cursor:
            countries = [str(row[0]) for row in await cursor.fetchall()]
        async with db.execute(
            "SELECT DISTINCT source FROM proxies "
            "WHERE source IS NOT NULL AND source != '' ORDER BY source"
        ) as cursor:
            sources = [str(row[0]) for row in await cursor.fetchall()]
        return countries, sources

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
    # Generic KV entries (runtime configuration)
    # ------------------------------------------------------------------

    async def get_kv(self, key: str) -> str | None:
        from time import time

        db = await self._get_db()
        async with db.execute(
            "SELECT value, expires_at FROM kv_store WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        if row["expires_at"] is not None and row["expires_at"] < time():
            await db.execute("DELETE FROM kv_store WHERE key = ?", (key,))
            await db.commit()
            return None
        return str(row["value"])

    async def set_kv(self, key: str, value: str, ttl_seconds: float | None = None) -> None:
        from time import time

        expires_at = time() + ttl_seconds if ttl_seconds is not None else None
        db = await self._get_db()
        await db.execute(
            "INSERT OR REPLACE INTO kv_store (key, value, expires_at) VALUES (?, ?, ?)",
            (key, value, expires_at),
        )
        await db.commit()

    async def delete_kv(self, key: str) -> bool:
        db = await self._get_db()
        result = await db.execute("DELETE FROM kv_store WHERE key = ?", (key,))
        await db.commit()
        return result.rowcount > 0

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
    # Dashboard-managed fetch sources
    # ------------------------------------------------------------------

    async def list_fetch_sources(self) -> list[FetchSource]:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM fetch_sources ORDER BY created_at, name"
        ) as cursor:
            rows = await cursor.fetchall()
        return [FetchSource.model_validate_json(row["payload"]) for row in rows]

    async def get_fetch_source(self, source_id: str) -> FetchSource | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM fetch_sources WHERE id = ?", (source_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return FetchSource.model_validate_json(row["payload"])

    async def get_fetch_source_by_name(self, name: str) -> FetchSource | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM fetch_sources WHERE name = ?", (name,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return FetchSource.model_validate_json(row["payload"])

    async def save_fetch_source(self, source: FetchSource) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO fetch_sources (id, name, payload, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (
                source.id,
                source.name,
                source.model_dump_json(),
                source.created_at,
                source.updated_at,
            ),
        )
        await db.commit()

    async def delete_fetch_source(self, source_id: str) -> bool:
        db = await self._get_db()
        result = await db.execute("DELETE FROM fetch_sources WHERE id = ?", (source_id,))
        await db.commit()
        return result.rowcount > 0

    # ------------------------------------------------------------------
    # Dashboard-managed selection rules
    # ------------------------------------------------------------------

    async def list_proxy_rules(self) -> list[ProxyRule]:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxy_rules "
            "ORDER BY priority DESC, created_at ASC, name ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [ProxyRule.model_validate_json(row["payload"]) for row in rows]

    async def get_proxy_rule(self, rule_id: str) -> ProxyRule | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM proxy_rules WHERE id = ?", (rule_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return ProxyRule.model_validate_json(row["payload"])

    async def save_proxy_rule(self, rule: ProxyRule) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO proxy_rules (id, name, priority, enabled, payload, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                priority = excluded.priority,
                enabled = excluded.enabled,
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (
                rule.id,
                rule.name,
                rule.priority,
                1 if rule.enabled else 0,
                rule.model_dump_json(),
                rule.created_at,
                rule.updated_at,
            ),
        )
        await db.commit()

    async def delete_proxy_rule(self, rule_id: str) -> bool:
        db = await self._get_db()
        result = await db.execute("DELETE FROM proxy_rules WHERE id = ?", (rule_id,))
        await db.commit()
        return result.rowcount > 0

    # ------------------------------------------------------------------
    # Downstream API keys and subscription tokens
    # ------------------------------------------------------------------

    async def list_api_keys(self) -> list[ApiKey]:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM api_keys ORDER BY created_at ASC, name ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [ApiKey.model_validate_json(row["payload"]) for row in rows]

    async def get_api_key(self, key_id: str) -> ApiKey | None:
        row = await self._get_api_key_row(key_id)
        if row is None:
            return None
        return ApiKey.model_validate_json(row["payload"])

    async def _get_api_key_row(self, key_id: str) -> aiosqlite.Row | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT id, payload, key_hash, subscription_token_hash "
            "FROM api_keys WHERE id = ?",
            (key_id,),
        ) as cursor:
            return await cursor.fetchone()

    async def get_api_key_hashes(self, key_id: str) -> tuple[str, str | None] | None:
        row = await self._get_api_key_row(key_id)
        if row is None:
            return None
        subscription_hash = row["subscription_token_hash"]
        return str(row["key_hash"]), (
            str(subscription_hash) if subscription_hash is not None else None
        )

    async def get_api_key_by_hash(self, key_hash: str) -> ApiKey | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM api_keys WHERE key_hash = ?", (key_hash,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return ApiKey.model_validate_json(row["payload"])

    async def get_api_key_by_subscription_hash(self, token_hash: str) -> ApiKey | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT payload FROM api_keys WHERE subscription_token_hash = ?",
            (token_hash,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return ApiKey.model_validate_json(row["payload"])

    async def save_api_key(
        self,
        key: ApiKey,
        key_hash: str,
        subscription_token_hash: str | None,
    ) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO api_keys
                (id, name, key_hash, subscription_token_hash, payload, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                key_hash = excluded.key_hash,
                subscription_token_hash = excluded.subscription_token_hash,
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (
                key.id,
                key.name,
                key_hash,
                subscription_token_hash,
                key.model_dump_json(),
                key.created_at,
                key.updated_at,
            ),
        )
        await db.commit()

    async def delete_api_key(self, key_id: str) -> bool:
        db = await self._get_db()
        result = await db.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
        await db.execute("DELETE FROM api_key_usage WHERE api_key_id = ?", (key_id,))
        await db.commit()
        return result.rowcount > 0

    async def touch_api_key(
        self,
        key_id: str,
        at: str,
        day: str,
        *,
        subscription: bool = False,
    ) -> ApiKey | None:
        row = await self._get_api_key_row(key_id)
        if row is None:
            return None
        key = ApiKey.model_validate_json(row["payload"])
        if subscription:
            key = key.model_copy(
                update={
                    "subscription_request_count": key.subscription_request_count + 1,
                    "subscription_last_used_at": at,
                }
            )
        else:
            key = key.model_copy(
                update={
                    "request_count": key.request_count + 1,
                    "last_used_at": at,
                }
            )
        db = await self._get_db()
        await db.execute(
            "UPDATE api_keys SET payload = ?, updated_at = ? WHERE id = ?",
            (key.model_dump_json(), at, key_id),
        )
        await db.execute(
            """
            INSERT INTO api_key_usage (api_key_id, day, requests, subscription_requests)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(api_key_id, day) DO UPDATE SET
                requests = requests + excluded.requests,
                subscription_requests = subscription_requests + excluded.subscription_requests
            """,
            (key_id, day, 0 if subscription else 1, 1 if subscription else 0),
        )
        await db.commit()
        return key

    async def get_api_key_daily_requests(
        self,
        key_id: str,
        day: str,
        *,
        subscription: bool = False,
    ) -> int:
        db = await self._get_db()
        column = "subscription_requests" if subscription else "requests"
        async with db.execute(
            f"SELECT {column} FROM api_key_usage WHERE api_key_id = ? AND day = ?",
            (key_id, day),
        ) as cursor:
            row = await cursor.fetchone()
        return int(row[0]) if row is not None else 0

    async def get_api_key_usage(self, key_id: str) -> list[ApiKeyUsageDay]:
        db = await self._get_db()
        async with db.execute(
            "SELECT day, requests, subscription_requests FROM api_key_usage "
            "WHERE api_key_id = ? ORDER BY day DESC LIMIT 90",
            (key_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            ApiKeyUsageDay(
                day=str(row["day"]),
                requests=int(row["requests"]),
                subscription_requests=int(row["subscription_requests"]),
            )
            for row in rows
        ]

    async def get_api_key_usage_map(self, day: str) -> dict[str, int]:
        db = await self._get_db()
        async with db.execute(
            "SELECT api_key_id, requests FROM api_key_usage WHERE day = ?", (day,)
        ) as cursor:
            rows = await cursor.fetchall()
        return {str(row["api_key_id"]): int(row["requests"]) for row in rows}

    # ------------------------------------------------------------------
    # Source health and cleanup helpers
    # ------------------------------------------------------------------

    async def delete_proxies(self, ids: list[str]) -> int:
        if not ids:
            return 0
        db = await self._get_db()
        deleted = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            cursor = await db.execute(
                f"DELETE FROM proxies WHERE id IN ({placeholders})", chunk
            )
            deleted += max(cursor.rowcount, 0)
        await db.commit()
        return deleted

    async def proxy_created_at_map(self) -> dict[str, str | None]:
        db = await self._get_db()
        async with db.execute("SELECT id, created_at FROM proxies") as cursor:
            rows = await cursor.fetchall()
        return {
            str(row["id"]): str(row["created_at"]) if row["created_at"] else None
            for row in rows
        }

    async def source_proxy_stats(self) -> dict[str, SourceProxyStats]:
        db = await self._get_db()
        stats: dict[str, SourceProxyStats] = {}
        async with db.execute(
            """
            SELECT source, COUNT(*),
                   SUM(CASE WHEN pool IN ('checked', 'elite') THEN 1 ELSE 0 END),
                   SUM(CASE WHEN pool = 'elite' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN pool = 'raw' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN pool = 'cooldown' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN pool = 'dead' THEN 1 ELSE 0 END),
                   AVG(latency_ms),
                   COALESCE(SUM(json_extract(payload, '$.success_count')), 0),
                   COALESCE(SUM(json_extract(payload, '$.fail_count')), 0)
            FROM proxies WHERE source IS NOT NULL GROUP BY source
            """
        ) as cursor:
            async for row in cursor:
                stats[str(row[0])] = SourceProxyStats(
                    total=int(row[1] or 0),
                    validated=int(row[2] or 0),
                    elite=int(row[3] or 0),
                    raw=int(row[4] or 0),
                    cooldown=int(row[5] or 0),
                    dead=int(row[6] or 0),
                    avg_latency_ms=float(row[7]) if row[7] is not None else None,
                    successes=int(row[8] or 0),
                    failures=int(row[9] or 0),
                )
        return stats

    @staticmethod
    def _health_record(row: aiosqlite.Row) -> SourceHealthRecord:
        return SourceHealthRecord(
            source=str(row["source"]),
            fetch_runs=int(row["fetch_runs"] or 0),
            fetch_failures=int(row["fetch_failures"] or 0),
            consecutive_failures=int(row["consecutive_failures"] or 0),
            last_fetch_at=row["last_fetch_at"],
            last_fetch_count=(
                int(row["last_fetch_count"]) if row["last_fetch_count"] is not None else None
            ),
            last_error=row["last_error"],
            validation_attempts=int(row["validation_attempts"] or 0),
            validation_successes=int(row["validation_successes"] or 0),
            auto_disabled_at=row["auto_disabled_at"],
            auto_disabled_reason=row["auto_disabled_reason"],
        )

    async def list_source_health(self) -> dict[str, SourceHealthRecord]:
        db = await self._get_db()
        async with db.execute("SELECT * FROM source_health") as cursor:
            rows = await cursor.fetchall()
        return {str(row["source"]): self._health_record(row) for row in rows}

    async def get_source_health(self, source: str) -> SourceHealthRecord | None:
        db = await self._get_db()
        async with db.execute(
            "SELECT * FROM source_health WHERE source = ?", (source,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._health_record(row) if row is not None else None

    async def record_source_fetch(
        self,
        source: str,
        *,
        ok: bool,
        fetched_count: int,
        error: str | None,
        at: str,
    ) -> None:
        db = await self._get_db()
        failed = 0 if ok else 1
        await db.execute(
            """
            INSERT INTO source_health
                (source, fetch_runs, fetch_failures, consecutive_failures,
                 last_fetch_at, last_fetch_count, last_error, updated_at)
            VALUES (?, 1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                fetch_runs = fetch_runs + 1,
                fetch_failures = fetch_failures + excluded.fetch_failures,
                consecutive_failures = CASE
                    WHEN excluded.fetch_failures = 0 THEN 0
                    ELSE consecutive_failures + 1
                END,
                last_fetch_at = excluded.last_fetch_at,
                last_fetch_count = excluded.last_fetch_count,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (source, failed, failed, at, fetched_count, error, at),
        )
        await db.commit()

    async def record_source_validations(
        self,
        counts: dict[str, tuple[int, int]],
        at: str,
    ) -> None:
        if not counts:
            return
        db = await self._get_db()
        await db.executemany(
            """
            INSERT INTO source_health
                (source, validation_attempts, validation_successes, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                validation_attempts = validation_attempts + excluded.validation_attempts,
                validation_successes = validation_successes + excluded.validation_successes,
                updated_at = excluded.updated_at
            """,
            [
                (source, attempts, successes, at)
                for source, (attempts, successes) in counts.items()
            ],
        )
        await db.commit()

    async def mark_source_auto_disabled(self, source: str, reason: str, at: str) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO source_health
                (source, auto_disabled_at, auto_disabled_reason, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                auto_disabled_at = excluded.auto_disabled_at,
                auto_disabled_reason = excluded.auto_disabled_reason,
                updated_at = excluded.updated_at
            """,
            (source, at, reason, at),
        )
        await db.commit()

    async def clear_source_auto_disable(self, source: str) -> None:
        db = await self._get_db()
        await db.execute(
            """
            UPDATE source_health SET
                consecutive_failures = 0,
                validation_attempts = 0,
                validation_successes = 0,
                auto_disabled_at = NULL,
                auto_disabled_reason = NULL,
                updated_at = ?
            WHERE source = ?
            """,
            (utc_now_iso(), source),
        )
        await db.commit()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _upsert_proxy(self, pool: ProxyPool, proxy: ProxyEndpoint) -> None:
        db = await self._get_db()
        await db.execute(
            """
            INSERT INTO proxies
                (id, pool, score, scheme, anonymity, source, country, payload,
                 last_checked_at, cooldown_until, latency_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                utc_now_iso(),
            ),
        )
        await db.commit()

    # Keep interface compatible with code that calls from_url
    @classmethod
    def from_url(cls, redis_url: str, **kwargs: object) -> SQLiteStore:
        """Compatibility shim — ignores the redis_url and creates a SQLite store."""
        return cls.from_path()
