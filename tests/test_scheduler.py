import asyncio
from types import SimpleNamespace

from app.core import scheduler as scheduler_module
from app.core.config import Settings
from app.core.scheduler import FETCH_JOB_ID, VALIDATE_JOB_ID, SchedulerService
from app.models.dashboard import ValidationJob
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso


def test_scheduler_registers_fetch_and_validate_jobs_without_running_them() -> None:
    settings = Settings(
        scheduler_enabled=True,
        fetch_interval_seconds=60,
        validate_interval_seconds=30,
    )
    scheduler = SchedulerService(settings, SQLiteStore(":memory:"))

    scheduler.register_jobs()

    assert set(scheduler.job_ids) == {FETCH_JOB_ID, VALIDATE_JOB_ID}
    assert scheduler.running is False


def test_scheduler_start_is_noop_when_disabled() -> None:
    settings = Settings(scheduler_enabled=False)
    scheduler = SchedulerService(settings, SQLiteStore(":memory:"))

    scheduler.start()

    assert scheduler.running is False
    assert scheduler.job_ids == []


def test_validation_drain_runs_full_batches_until_backlog_is_empty() -> None:
    settings = Settings(
        scheduler_enabled=True,
        validate_batch_size=100,
    )
    scheduler = SchedulerService(settings, SQLiteStore(":memory:"))
    pending = [100, 100, 40]
    calls = 0

    async def fake_validate(limit: int | None = None) -> ValidationJob:
        nonlocal calls
        calls += 1
        checked = pending.pop(0)
        return ValidationJob(
            id=f"job-{calls}",
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
            checked_count=checked,
            success_count=0,
            fail_count=checked,
            timeout_count=0,
            status="finished",
        )

    scheduler.run_validate_once = fake_validate  # type: ignore[method-assign]

    asyncio.run(scheduler._drain_validation_loop())

    assert calls == 3
    assert pending == []


def test_fetch_job_schedules_validation_drain(monkeypatch) -> None:
    settings = Settings(scheduler_enabled=True, validate_batch_size=100)
    scheduler = SchedulerService(settings, SQLiteStore(":memory:"))
    validate_calls: list[int | None] = []

    class FakeFetchService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def fetch_to_raw_pool_with_report(self) -> SimpleNamespace:
            return SimpleNamespace(
                provider_results=[],
                stored=[],
                new_count=0,
                fetched_at=utc_now_iso(),
            )

    class FakeHealthService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def record_fetch_results(self, *args: object, **kwargs: object) -> None:
            return None

        async def evaluate_auto_disable(self) -> list[str]:
            return []

    async def fake_load_dynamic_providers(*args: object, **kwargs: object) -> list[object]:
        return []

    async def fake_validate(limit: int | None = None) -> ValidationJob:
        validate_calls.append(limit)
        return ValidationJob(
            id="job-drain",
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
            checked_count=0,
            success_count=0,
            fail_count=0,
            timeout_count=0,
            status="finished",
        )

    monkeypatch.setattr(scheduler_module, "load_dynamic_providers", fake_load_dynamic_providers)
    monkeypatch.setattr(scheduler_module, "FetchService", FakeFetchService)
    monkeypatch.setattr(scheduler_module, "SourceHealthService", FakeHealthService)
    scheduler.run_validate_once = fake_validate  # type: ignore[method-assign]

    async def run() -> None:
        await scheduler.run_fetch_once()
        assert scheduler._drain_task is not None
        await scheduler._drain_task

    asyncio.run(run())

    assert validate_calls == [None]


def test_periodic_validation_job_drains_expired_cooldown_backlog() -> None:
    settings = Settings(
        scheduler_enabled=True,
        validate_batch_size=100,
        performance_governor_enabled=False,
    )
    scheduler = SchedulerService(settings, SQLiteStore(":memory:"))
    calls = 0

    async def fake_validate(limit: int | None = None) -> ValidationJob:
        nonlocal calls
        calls += 1
        return ValidationJob(
            id="job-periodic",
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
            checked_count=0,
            success_count=0,
            fail_count=0,
            timeout_count=0,
            status="finished",
        )

    scheduler.run_validate_once = fake_validate  # type: ignore[method-assign]

    async def run() -> None:
        await scheduler._run_validate_job()
        assert scheduler._drain_task is not None
        await scheduler._drain_task

    asyncio.run(run())

    assert calls == 1
