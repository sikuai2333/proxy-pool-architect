import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from time import perf_counter

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger

from app.core.config import Settings
from app.models.dashboard import ValidationJob
from app.providers.manager import ProviderManager
from app.services.cleanup_service import CleanupService, load_cleanup_settings
from app.services.cooldown_service import CooldownService
from app.services.fetch_service import FetchService
from app.services.geo_service import GeoResolver
from app.services.performance_governor import PerformanceGovernor
from app.services.runtime_activity_service import RuntimeActivityService
from app.services.source_health_service import SourceHealthService
from app.services.source_service import load_dynamic_providers
from app.services.validate_service import ValidateService
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso
from app.validators.anonymity import AnonymityValidator
from app.validators.connectivity import ConnectivityValidator
from app.validators.original_ip import OriginalIpResolver
from app.validators.protocol import ProtocolValidator

FETCH_JOB_ID = "fetch_proxies"
VALIDATE_JOB_ID = "validate_proxies"
FIRST_VALIDATE_DELAY_SECONDS = 20


class SchedulerService:
    def __init__(
        self,
        settings: Settings,
        store: SQLiteStore,
        runtime_activity: RuntimeActivityService | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._runtime_activity = runtime_activity or RuntimeActivityService()
        self._scheduler = AsyncIOScheduler(timezone="UTC")
        self._registered = False
        self._validate_lock = asyncio.Lock()
        self._fetch_lock = asyncio.Lock()
        self._drain_task: asyncio.Task[None] | None = None
        self._performance_governor = PerformanceGovernor.from_settings(settings)
        self._ip_resolver = OriginalIpResolver(
            settings.validator_ip_echo_url,
            timeout_seconds=settings.validate_timeout_seconds,
        )

    @property
    def job_ids(self) -> list[str]:
        return [job.id for job in self._scheduler.get_jobs()]

    @property
    def running(self) -> bool:
        return self._scheduler.running

    def register_jobs(self) -> None:
        if self._registered:
            return
        self._upsert_jobs()
        self._registered = True

    def start(self) -> None:
        if not self._settings.scheduler_enabled:
            logger.info("Scheduler disabled")
            return

        self.register_jobs()
        if not self._scheduler.running:
            self._scheduler.start()
            logger.info("Scheduler started with jobs: {}", self.job_ids)

    def shutdown(self) -> None:
        if self._drain_task is not None and not self._drain_task.done():
            self._drain_task.cancel()
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("Scheduler stopped")

    async def aclose(self) -> None:
        """Stop jobs and wait for the background validation drain to exit."""
        self.shutdown()
        task = self._drain_task
        if task is not None and not task.done():
            with suppress(asyncio.CancelledError):
                await task
        self._drain_task = None

    def refresh_jobs(self) -> None:
        self._performance_governor.set_max_concurrency(self._settings.validate_concurrency)
        if not self._settings.scheduler_enabled:
            return
        self._upsert_jobs()
        self._registered = True

    async def run_validate_once(self, limit: int | None = None) -> ValidationJob:
        async with self._validate_lock:
            return await self._execute_validate_job(limit=limit)

    async def run_fetch_once(self) -> None:
        await self._run_fetch_job()

    def _upsert_jobs(self) -> None:
        # Run both jobs shortly after start instead of waiting a full interval
        # (previously a fresh deployment stayed empty for 30 minutes). On a
        # settings refresh the existing schedule is kept.
        now = datetime.now(UTC)
        first_fetch = (
            {} if self._scheduler.get_job(FETCH_JOB_ID) else {"next_run_time": now}
        )
        first_validate = (
            {}
            if self._scheduler.get_job(VALIDATE_JOB_ID)
            else {"next_run_time": now + timedelta(seconds=FIRST_VALIDATE_DELAY_SECONDS)}
        )
        self._scheduler.add_job(
            self._run_fetch_job,
            trigger=IntervalTrigger(seconds=self._settings.fetch_interval_seconds),
            id=FETCH_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            **first_fetch,
        )
        self._scheduler.add_job(
            self._run_validate_job,
            trigger=IntervalTrigger(seconds=self._settings.validate_interval_seconds),
            id=VALIDATE_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            **first_validate,
        )

    async def _run_fetch_job(self) -> None:
        async with self._fetch_lock:
            await self._execute_fetch_job()

    async def _execute_fetch_job(self) -> None:
        started_at = perf_counter()
        self._runtime_activity.record_event(
            "fetch_started",
            "info",
            "Background fetch job started.",
        )
        logger.info("Fetch job started")
        try:
            dynamic_providers = await load_dynamic_providers(self._store, self._settings)
            provider_manager = ProviderManager.from_settings(
                self._settings, extra_providers=dynamic_providers
            )
            service = FetchService(
                provider_manager,
                self._store,
                geo_resolver=GeoResolver.from_settings(self._settings),
            )
            report = await service.fetch_to_raw_pool_with_report()
        except Exception as exc:
            self._runtime_activity.record_event(
                "fetch_failed",
                "warning",
                f"Fetch job failed: {exc.__class__.__name__}",
            )
            logger.opt(exception=exc).warning("Fetch job failed: {}", exc.__class__.__name__)
            return

        self._runtime_activity.record_provider_fetch_results(
            report.provider_results,
            report.fetched_at,
        )
        try:
            health_service = SourceHealthService(self._store, self._settings)
            await health_service.record_fetch_results(
                report.provider_results, report.fetched_at
            )
            auto_disabled = await health_service.evaluate_auto_disable()
            if auto_disabled:
                self._runtime_activity.record_event(
                    "source_auto_disabled",
                    "warning",
                    "Auto-disabled unhealthy source(s): " + ", ".join(auto_disabled),
                    created_at=report.fetched_at,
                )
        except Exception as exc:
            logger.opt(exception=exc).warning(
                "Source health update failed: {}", exc.__class__.__name__
            )
        self._runtime_activity.record_event(
            "fetch_finished",
            "info",
            (
                f"Fetch job collected {len(report.stored)} unique proxies, "
                f"{report.new_count} new in raw pool."
            ),
            created_at=report.fetched_at,
        )
        failed = [result.name for result in report.provider_results if result.error]
        if failed:
            self._runtime_activity.record_event(
                "fetch_provider_failed",
                "warning",
                f"{len(failed)} provider(s) failed: {', '.join(failed[:10])}",
                created_at=report.fetched_at,
            )
        logger.info(
            "Fetch job finished: unique={} new={} failed_providers={} duration_ms={}",
            len(report.stored),
            report.new_count,
            len(failed),
            self._elapsed_ms(started_at),
        )
        # Validate new proxies right away instead of waiting for the next
        # periodic validation tick. The drain loop keeps running full batches
        # in the background until the raw backlog is processed.
        self._schedule_validation_drain()

    def _schedule_validation_drain(self) -> None:
        if not self._settings.scheduler_enabled:
            return
        if self._drain_task is not None and not self._drain_task.done():
            return
        self._drain_task = asyncio.create_task(self._drain_validation_loop())

    async def _drain_validation_loop(self) -> None:
        batches = 0
        processed = 0
        logger.info("Post-fetch validation drain started")
        try:
            while True:
                job = await self.run_validate_once()
                if job.status != "finished":
                    break
                batches += 1
                processed += job.checked_count
                if job.checked_count < self._settings.validate_batch_size:
                    break
                # Between batches let the performance governor reduce request
                # frequency when the host is under pressure.
                decision = self._performance_governor.sample_and_adjust()
                if decision.throttle_seconds > 0:
                    logger.info(
                        "Performance governor throttling validation: status={} "
                        "cpu={} memory={} load_per_core={} concurrency={} sleep_seconds={}",
                        decision.status,
                        decision.load.cpu_percent,
                        decision.load.memory_percent,
                        decision.load.load_per_core,
                        decision.concurrency,
                        decision.throttle_seconds,
                    )
                    await asyncio.sleep(decision.throttle_seconds)
                else:
                    # Yield to the event loop between batches so API requests and
                    # other jobs are not starved by a large backlog.
                    await asyncio.sleep(0)
        except asyncio.CancelledError:
            logger.info(
                "Post-fetch validation drain cancelled: batches={} processed={}",
                batches,
                processed,
            )
            raise
        except Exception as exc:
            logger.opt(exception=exc).warning(
                "Post-fetch validation drain failed: {}", exc.__class__.__name__
            )
        else:
            logger.info(
                "Post-fetch validation drain finished: batches={} processed={}",
                batches,
                processed,
            )
        finally:
            self._runtime_activity.prune_expired()

    async def _run_validate_job(self) -> None:
        if self._settings.performance_governor_enabled:
            decision = self._performance_governor.sample_and_adjust()
            if decision.status == "overloaded":
                logger.info(
                    "Skipping periodic validation while host load is high: "
                    "cpu={} memory={} load_per_core={}",
                    decision.load.cpu_percent,
                    decision.load.memory_percent,
                    decision.load.load_per_core,
                )
                return
        # A periodic tick also drains backlogs (for example cooldown entries
        # that just expired) instead of stopping after a single batch.
        self._schedule_validation_drain()

    async def _execute_validate_job(
        self,
        limit: int | None = None,
    ) -> ValidationJob:
        started_at = perf_counter()
        job_started_at = utc_now_iso()
        self._runtime_activity.record_event(
            "validation_started",
            "info",
            "Background validation job started.",
            created_at=job_started_at,
        )
        logger.info("Validate job started")
        batch_size = limit or self._settings.validate_batch_size
        try:
            original_ips: set[str] = set()
            if self._settings.validator_original_ip:
                original_ips.add(self._settings.validator_original_ip)
            else:
                original_ips = await self._ip_resolver.resolve()
            service = ValidateService(
                store=self._store,
                protocol_validator=ProtocolValidator(),
                connectivity_validator=ConnectivityValidator(
                    test_url=self._settings.test_url,
                    timeout_seconds=self._settings.validate_timeout_seconds,
                    expect_text=self._settings.test_expect_text,
                    connect_timeout_seconds=self._settings.validate_connect_timeout_seconds,
                ),
                anonymity_validator=AnonymityValidator(
                    test_url=self._settings.anonymity_test_url,
                    timeout_seconds=self._settings.validate_timeout_seconds,
                    original_ips=original_ips,
                    connect_timeout_seconds=self._settings.validate_connect_timeout_seconds,
                ),
                concurrency=self._settings.validate_concurrency,
                min_elite_score=self._settings.min_elite_score,
                cooldown_seconds=self._settings.cooldown_seconds,
                governor=self._performance_governor,
                validation_timeout_seconds=self._settings.validate_timeout_seconds,
                dead_fail_threshold=self._settings.dead_fail_threshold,
            )
            released = await CooldownService(self._store).release_expired(limit=batch_size)

            # Already validated proxies go stale quickly (free proxies live for
            # minutes to hours), so part of every batch re-checks the oldest
            # checked/elite entries instead of only ever looking at raw ones.
            stale_before = (
                datetime.now(UTC)
                - timedelta(seconds=self._settings.revalidate_interval_seconds)
            ).isoformat()
            stale = await self._store.list_stale_validated(
                stale_before,
                limit=max(batch_size // 3, 1),
            )
            raw = await self._store.list_raw_for_validation(limit=batch_size - len(stale))
            if len(raw) < batch_size - len(stale):
                known = {proxy.id for proxy in stale}
                extra = await self._store.list_stale_validated(
                    stale_before,
                    limit=batch_size - len(raw),
                )
                stale.extend(proxy for proxy in extra if proxy.id not in known)
                stale = stale[: batch_size - len(raw)]
            outcomes = await service.validate_proxies([*stale, *raw])

            dead_before = (
                datetime.now(UTC) - timedelta(seconds=self._settings.dead_retention_seconds)
            ).isoformat()
            purged = await self._store.purge_dead(dead_before)
            await self._store.purge_expired_kv()

            health_service = SourceHealthService(self._store, self._settings)
            await health_service.record_validation_outcomes(outcomes)
            auto_disabled = await health_service.evaluate_auto_disable()
            if auto_disabled:
                self._runtime_activity.record_event(
                    "source_auto_disabled",
                    "warning",
                    "Auto-disabled unhealthy source(s): " + ", ".join(auto_disabled),
                )
            cleanup_policy = await load_cleanup_settings(self._store, self._settings)
            cleaned = await CleanupService(self._store, cleanup_policy).run()
            cleanup_removed = cleaned.total_removed
        except Exception as exc:
            finished_at = utc_now_iso()
            failed_job = ValidationJob(
                id=f"job-{round(started_at * 1000)}",
                started_at=job_started_at,
                finished_at=finished_at,
                checked_count=0,
                success_count=0,
                fail_count=0,
                timeout_count=0,
                status="failed",
            )
            self._runtime_activity.record_validation_job(failed_job)
            self._runtime_activity.record_event(
                "validation_failed",
                "warning",
                f"Validation job failed: {exc.__class__.__name__}",
                created_at=finished_at,
            )
            logger.opt(exception=exc).warning(
                "Validate job failed: {}", exc.__class__.__name__
            )
            return failed_job

        success_count = sum(
            1
            for outcome in outcomes
            if outcome.target_pool in {"checked", "elite"}
        )
        fail_count = len(outcomes) - success_count
        timeout_count = sum(
            1
            for outcome in outcomes
            for result in (outcome.connectivity, outcome.anonymity)
            if (
                result is not None
                and result.error is not None
                and "timeout" in result.error.casefold()
            )
        )
        finished_at = utc_now_iso()
        finished_job = ValidationJob(
            id=f"job-{round(started_at * 1000)}",
            started_at=job_started_at,
            finished_at=finished_at,
            checked_count=len(outcomes),
            success_count=success_count,
            fail_count=fail_count,
            timeout_count=timeout_count,
            status="finished",
        )
        self._runtime_activity.record_validation_job(finished_job)
        self._runtime_activity.record_event(
            "validation_finished",
            "info",
            f"Validation job processed {len(outcomes)} proxies with {success_count} successes.",
            created_at=finished_at,
        )
        logger.info(
            "Validate job finished: released={} validated={} revalidated={} ok={} "
            "purged_dead={} cleaned={} duration_ms={}",
            len(released),
            len(outcomes),
            len(stale),
            success_count,
            purged,
            cleanup_removed,
            self._elapsed_ms(started_at),
        )
        return finished_job

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return max(round((perf_counter() - started_at) * 1000), 0)
