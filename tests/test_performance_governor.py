import asyncio

from app.services.performance_governor import (
    AdaptiveConcurrencyLimiter,
    PerformanceGovernor,
    SystemLoad,
)


class FakeSampler:
    def __init__(self, samples: list[SystemLoad]) -> None:
        self._samples = samples
        self._last = samples[-1]

    def sample(self) -> SystemLoad:
        if self._samples:
            self._last = self._samples.pop(0)
        return self._last


LOW_LOAD = SystemLoad(cpu_percent=20.0, memory_percent=45.0, load_per_core=0.2)
HIGH_LOAD = SystemLoad(cpu_percent=96.0, memory_percent=60.0, load_per_core=0.5)


def test_governor_ramps_concurrency_up_when_load_is_low() -> None:
    governor = PerformanceGovernor(
        max_concurrency=100,
        min_concurrency=8,
        sampler=FakeSampler([HIGH_LOAD, LOW_LOAD]),
    )
    # Starts conservative while the host is already under pressure.
    assert governor.current_limit == 8

    decisions = [governor.sample_and_adjust() for _ in range(6)]

    assert [decision.status for decision in decisions] == ["low"] * 6
    assert decisions[-1].concurrency == 100
    assert decisions[-1].throttle_seconds == 0.0
    assert governor.current_limit == 100


def test_governor_reduces_concurrency_and_throttles_when_overloaded() -> None:
    governor = PerformanceGovernor(
        max_concurrency=400,
        min_concurrency=8,
        max_throttle_seconds=10.0,
        sampler=FakeSampler([LOW_LOAD, HIGH_LOAD, HIGH_LOAD, HIGH_LOAD]),
    )
    assert governor.current_limit == 400

    first = governor.sample_and_adjust()
    second = governor.sample_and_adjust()
    third = governor.sample_and_adjust()

    assert first.status == "overloaded"
    assert first.concurrency == 260
    assert first.throttle_seconds == 2.0
    assert second.concurrency == 130
    assert second.throttle_seconds == 4.0
    assert third.concurrency == 65
    assert third.throttle_seconds == 8.0
    assert governor.is_overloaded() is True


def test_governor_treats_high_memory_and_load_as_overloaded() -> None:
    memory_heavy = SystemLoad(cpu_percent=10.0, memory_percent=94.0, load_per_core=0.1)
    governor = PerformanceGovernor(
        max_concurrency=80,
        min_concurrency=4,
        sampler=FakeSampler([LOW_LOAD, memory_heavy]),
    )
    decision = governor.sample_and_adjust()
    assert decision.status == "overloaded"
    assert decision.concurrency < 80
    assert decision.throttle_seconds > 0

    load_heavy = SystemLoad(cpu_percent=10.0, memory_percent=40.0, load_per_core=2.5)
    governor2 = PerformanceGovernor(
        max_concurrency=80,
        min_concurrency=4,
        sampler=FakeSampler([LOW_LOAD, load_heavy]),
    )
    assert governor2.sample_and_adjust().status == "overloaded"


def test_governor_disabled_keeps_configured_concurrency() -> None:
    governor = PerformanceGovernor(
        max_concurrency=120,
        min_concurrency=8,
        enabled=False,
        sampler=FakeSampler([HIGH_LOAD, HIGH_LOAD]),
    )
    decision = governor.sample_and_adjust()
    assert decision.status == "disabled"
    assert decision.concurrency == 120
    assert decision.throttle_seconds == 0.0


def test_adaptive_limiter_lowers_and_raises_limit_at_runtime() -> None:
    async def run() -> None:
        limiter = AdaptiveConcurrencyLimiter(2, min_limit=1, max_limit=4)
        await limiter.acquire()
        await limiter.acquire()
        acquired: list[str] = []

        async def waiter() -> None:
            await limiter.acquire()
            acquired.append("acquired")

        task = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert acquired == []

        # Lowering the limit while at capacity must keep new work blocked.
        limiter.set_limit(1)
        limiter.release()
        await asyncio.sleep(0)
        assert acquired == []
        assert limiter.active == 1

        limiter.release()
        await asyncio.wait_for(task, timeout=1)
        assert acquired == ["acquired"]
        assert limiter.active == 1
        limiter.release()
        assert limiter.active == 0

    asyncio.run(run())
