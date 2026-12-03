import asyncio

from app.models.proxy import ProxyEndpoint, ProxyPool
from app.models.validation import ProxyValidationOutcome, ValidationResult
from app.services.scoring_service import apply_validation_score
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_plus_seconds_iso
from app.validators.anonymity import AnonymityValidator
from app.validators.connectivity import ConnectivityValidator
from app.validators.protocol import ProtocolValidator


class ValidateService:
    def __init__(
        self,
        store: SQLiteStore,
        protocol_validator: ProtocolValidator,
        connectivity_validator: ConnectivityValidator,
        anonymity_validator: AnonymityValidator,
        concurrency: int = 100,
        min_elite_score: int = 80,
        cooldown_seconds: int = 1800,
    ) -> None:
        self._store = store
        self._protocol_validator = protocol_validator
        self._connectivity_validator = connectivity_validator
        self._anonymity_validator = anonymity_validator
        self._semaphore = asyncio.Semaphore(concurrency)
        self._min_elite_score = min_elite_score
        self._cooldown_seconds = cooldown_seconds

    async def validate_pool(
        self,
        pool: ProxyPool = "raw",
        limit: int = 100,
    ) -> list[ProxyValidationOutcome]:
        if pool == "raw":
            proxies = await self._store.list_raw_for_validation(limit=limit)
        else:
            proxies = await self._store.list_proxies(pool, limit=limit, offset=0)
        return await self.validate_proxies(proxies)

    async def validate_proxies(
        self,
        proxies: list[ProxyEndpoint],
    ) -> list[ProxyValidationOutcome]:
        """Validate proxies from any pool; each keeps its own source pool."""
        return await asyncio.gather(
            *(self.validate_proxy(proxy, from_pool=proxy.status) for proxy in proxies)
        )

    async def validate_proxy(
        self,
        proxy: ProxyEndpoint,
        from_pool: ProxyPool = "raw",
    ) -> ProxyValidationOutcome:
        async with self._semaphore:
            protocol = await self._protocol_validator.validate(proxy)
            connectivity: ValidationResult | None = None
            anonymity: ValidationResult | None = None

            if protocol.ok:
                connectivity = await self._connectivity_validator.validate(proxy)
            if connectivity is not None and connectivity.ok:
                anonymity = await self._anonymity_validator.validate(proxy)

            updated_proxy = apply_validation_score(proxy, protocol, connectivity, anonymity)
            target_pool = self._target_pool(updated_proxy, protocol, connectivity, anonymity)
            updated_proxy = self._apply_target_state(updated_proxy, target_pool)
            # One upsert moves the proxy between pools; a separate delete would
            # double the writes and leave a window where the proxy is missing.
            stored_proxy = await self._store.save_proxy(target_pool, updated_proxy)

            return ProxyValidationOutcome(
                proxy_id=proxy.id,
                target_pool=target_pool,
                proxy=stored_proxy,
                protocol=protocol,
                connectivity=connectivity,
                anonymity=anonymity,
            )

    def _target_pool(
        self,
        proxy: ProxyEndpoint,
        protocol: ValidationResult,
        connectivity: ValidationResult | None,
        anonymity: ValidationResult | None,
    ) -> ProxyPool:
        if not protocol.ok:
            return "dead"
        if connectivity is None or not connectivity.ok:
            if proxy.consecutive_fail_count >= 5:
                return "dead"
            return "cooldown"
        if (
            anonymity is not None
            and anonymity.ok
            and anonymity.anonymity == "elite"
            and proxy.score >= self._min_elite_score
        ):
            return "elite"
        return "checked"

    def _apply_target_state(
        self,
        proxy: ProxyEndpoint,
        target_pool: ProxyPool,
    ) -> ProxyEndpoint:
        if target_pool == "cooldown":
            return proxy.model_copy(
                update={"cooldown_until": utc_plus_seconds_iso(self._cooldown_seconds)}
            )
        return proxy.model_copy(update={"cooldown_until": None})
