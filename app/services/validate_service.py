import asyncio
from contextlib import suppress
from time import perf_counter

from loguru import logger

from app.models.proxy import ProxyEndpoint, ProxyPool
from app.models.validation import ProxyValidationOutcome, ValidationResult
from app.services.performance_governor import AdaptiveConcurrencyLimiter, PerformanceGovernor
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
        cooldown_seconds: int = 300,
        governor: PerformanceGovernor | None = None,
        validation_timeout_seconds: float | None = None,
        dead_fail_threshold: int = 2,
    ) -> None:
        self._store = store
        self._protocol_validator = protocol_validator
        self._connectivity_validator = connectivity_validator
        self._anonymity_validator = anonymity_validator
        self._validation_timeout_seconds = validation_timeout_seconds
        self._governor = governor if governor is not None and governor.enabled else None
        if self._governor is not None:
            self._limiter = AdaptiveConcurrencyLimiter(
                self._governor.current_limit,
                min_limit=self._governor.min_concurrency,
                max_limit=concurrency,
            )
        else:
            self._limiter = AdaptiveConcurrencyLimiter(
                concurrency,
                min_limit=concurrency,
                max_limit=concurrency,
            )
        self._min_elite_score = min_elite_score
        self._cooldown_seconds = cooldown_seconds
        self._dead_fail_threshold = max(1, dead_fail_threshold)

    @property
    def concurrency_limit(self) -> int:
        return self._limiter.limit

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
        """Validate proxies concurrently and persist all outcomes in one commit."""
        if not proxies:
            return []

        monitor: asyncio.Task[None] | None = None
        if self._governor is not None:
            monitor = asyncio.create_task(self._monitor_performance())
        try:
            outcomes = await asyncio.gather(
                *(
                    self._validate_and_prepare(proxy, from_pool=proxy.status)
                    for proxy in proxies
                )
            )
        finally:
            if monitor is not None:
                monitor.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor

        # One SQLite transaction instead of one commit per proxy: with large
        # batches the per-row fsync was a measurable part of validation time.
        await self._store.save_proxies_bulk(
            [(outcome.target_pool, outcome.proxy) for outcome in outcomes]
        )
        return list(outcomes)

    async def validate_proxy(
        self,
        proxy: ProxyEndpoint,
        from_pool: ProxyPool = "raw",
    ) -> ProxyValidationOutcome:
        outcome = await self._validate_and_prepare(proxy, from_pool=from_pool)
        stored_proxy = await self._store.save_proxy(outcome.target_pool, outcome.proxy)
        return outcome.model_copy(update={"proxy": stored_proxy})

    async def _validate_and_prepare(
        self,
        proxy: ProxyEndpoint,
        from_pool: ProxyPool = "raw",
    ) -> ProxyValidationOutcome:
        del from_pool  # Kept for backward compatibility with callers/tests.
        async with self._limiter:
            started_at = perf_counter()
            protocol = await self._protocol_validator.validate(proxy)
            connectivity: ValidationResult | None = None
            anonymity: ValidationResult | None = None

            if protocol.ok:
                connectivity = await self._connectivity_validator.validate(proxy)
            if connectivity is not None and connectivity.ok:
                if self._validation_timeout_seconds is None:
                    anonymity = await self._anonymity_validator.validate(proxy)
                else:
                    remaining = self._validation_timeout_seconds - (perf_counter() - started_at)
                    if remaining <= 0.05:
                        # The whole proxy validation shares one deadline so the
                        # anonymity step cannot double the worst-case tail.
                        anonymity = ValidationResult(
                            validator="anonymity",
                            ok=False,
                            error="timeout",
                        )
                    else:
                        anonymity = await self._anonymity_validator.validate(
                            proxy, timeout_seconds=remaining
                        )

            updated_proxy = apply_validation_score(proxy, protocol, connectivity, anonymity)
            target_pool = self._target_pool(updated_proxy, protocol, connectivity, anonymity)
            updated_proxy = self._apply_target_state(updated_proxy, target_pool)
            stored_proxy = updated_proxy.model_copy(update={"status": target_pool})

            return ProxyValidationOutcome(
                proxy_id=proxy.id,
                target_pool=target_pool,
                proxy=stored_proxy,
                protocol=protocol,
                connectivity=connectivity,
                anonymity=anonymity,
            )

    async def _monitor_performance(self) -> None:
        governor = self._governor
        if governor is None:
            return
        while True:
            await asyncio.sleep(governor.sample_interval_seconds)
            try:
                decision = governor.sample_and_adjust()
            except Exception as exc:
                logger.opt(exception=exc).warning(
                    "Performance governor sample failed: {}", exc.__class__.__name__
                )
                continue
            self._limiter.set_limit(decision.concurrency)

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
            if proxy.consecutive_fail_count >= self._dead_fail_threshold:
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
